// atv-capture - the "QuickTime method" for the Streaming Device Fleet Controller (macOS only).
//
// macOS can show an Apple TV's screen as a video source (QuickTime Player: File > New Movie Recording, pick the
// Apple TV). This helper does the same from code:
//   1. switches on CoreMediaIO screen-capture devices (kCMIOHardwarePropertyAllowScreenCaptureDevices),
//   2. lists video sources (an Apple TV on the same network appears after a few seconds),
//   3. captures frames from one of them as JPEG.
//
// Commands (all output is JSON on stdout, one object per line, except the frames of `stream`):
//   atv-capture list [--wait SECONDS]
//   atv-capture capture <device-id> [--seconds S] [--out FILE.jpg] [--width W]
//   atv-capture stream <device-id> [--fps N] [--width W]
//       binary on stdout: repeated [4-byte big-endian length][JPEG bytes]; status JSON lines on stderr
//
// Protected video (FairPlay / HDCP) arrives black - that is Apple's protection and is expected.
// The first connection to an Apple TV may ask for the AirPlay code shown on the TV.

import AVFoundation
import CoreImage
import CoreMediaIO
import ImageIO
import Foundation

setvbuf(stdout, nil, _IOFBF, 1 << 20)

func emit(_ obj: [String: Any], to handle: FileHandle = .standardOutput) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) {
        handle.write(data)
        handle.write("\n".data(using: .utf8)!)
    }
}

func fail(_ code: String, _ message: String) -> Never {
    emit(["ok": false, "error": code, "message": message])
    exit(1)
}

func allowScreenCaptureDevices() -> Bool {
    var address = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain))
    var allow: UInt32 = 1
    let status = CMIOObjectSetPropertyData(CMIOObjectID(kCMIOObjectSystemObject), &address, 0, nil,
                                           UInt32(MemoryLayout<UInt32>.size), &allow)
    return status == 0
}

func allDevices() -> [AVCaptureDevice] {
    var types: [AVCaptureDevice.DeviceType] = [.builtInWideAngleCamera]
    if #available(macOS 14.0, *) {
        types.append(.external)
    } else {
        types.append(.externalUnknown)
    }
    var seen = Set<String>()
    var out: [AVCaptureDevice] = []
    for media in [AVMediaType.muxed, AVMediaType.video] {
        let session = AVCaptureDevice.DiscoverySession(deviceTypes: types, mediaType: media, position: .unspecified)
        for d in session.devices where !seen.contains(d.uniqueID) {
            seen.insert(d.uniqueID)
            out.append(d)
        }
    }
    return out
}

func describe(_ d: AVCaptureDevice) -> [String: Any] {
    let looksLikeAppleTV = d.modelID.lowercased().contains("appletv") || d.localizedName.lowercased().contains("apple tv")
    return ["id": d.uniqueID, "name": d.localizedName, "model": d.modelID, "manufacturer": d.manufacturer,
            "muxed": d.hasMediaType(.muxed), "apple_tv_like": looksLikeAppleTV]
}

func spin(_ seconds: Double) {
    RunLoop.current.run(until: Date().addingTimeInterval(seconds))
}

func arg(_ name: String, _ def: Double) -> Double {
    let a = CommandLine.arguments
    if let i = a.firstIndex(of: name), i + 1 < a.count, let v = Double(a[i + 1]) { return v }
    return def
}

func argString(_ name: String) -> String? {
    let a = CommandLine.arguments
    if let i = a.firstIndex(of: name), i + 1 < a.count { return a[i + 1] }
    return nil
}

func ensureCameraPermission() {
    // Capturing an external source counts as camera access for macOS privacy (asked once, for the app).
    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized:
        return
    case .notDetermined:
        let sem = DispatchSemaphore(value: 0)
        var granted = false
        AVCaptureDevice.requestAccess(for: .video) { ok in granted = ok; sem.signal() }
        while sem.wait(timeout: .now() + 0.1) == .timedOut { spin(0.05) }
        if !granted { fail("PERMISSION_DENIED", "Camera access was refused. Allow it in System Settings > Privacy & Security > Camera.") }
    default:
        fail("PERMISSION_DENIED", "Camera access is off for this app. Turn it on in System Settings > Privacy & Security > Camera.")
    }
}

func findDevice(_ id: String, wait: Double) -> AVCaptureDevice {
    let deadline = Date().addingTimeInterval(wait)
    repeat {
        if let d = allDevices().first(where: { $0.uniqueID == id }) { return d }
        spin(0.25)
    } while Date() < deadline
    fail("NOT_FOUND", "That video source is not available (is the Apple TV on and on the same network?).")
}

final class FrameGrabber: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    let width: Double
    let onFrame: (Data, Int, Int) -> Void
    var frames = 0
    var firstFrameAt: Date?
    var minInterval: Double
    var lastEmit = Date.distantPast

    init(width: Double, fps: Double, onFrame: @escaping (Data, Int, Int) -> Void) {
        self.width = width
        self.minInterval = fps > 0 ? 1.0 / fps : 0
        self.onFrame = onFrame
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        frames += 1
        if firstFrameAt == nil { firstFrameAt = Date() }
        let now = Date()
        if now.timeIntervalSince(lastEmit) < minInterval { return }
        lastEmit = now
        guard let pixels = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        var image = CIImage(cvPixelBuffer: pixels)
        let w = image.extent.width
        if width > 0 && w > width {
            let s = width / w
            image = image.transformed(by: CGAffineTransform(scaleX: s, y: s))
        }
        let cs = CGColorSpace(name: CGColorSpace.sRGB)!
        let opts: [CIImageRepresentationOption: Any] = [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.75]
        if let jpeg = ciContext.jpegRepresentation(of: image, colorSpace: cs, options: opts) {
            onFrame(jpeg, Int(image.extent.width), Int(image.extent.height))
        }
    }
}

func startSession(_ device: AVCaptureDevice, grabber: FrameGrabber) -> AVCaptureSession {
    let session = AVCaptureSession()
    do {
        let input = try AVCaptureDeviceInput(device: device)
        guard session.canAddInput(input) else { fail("INPUT_REFUSED", "macOS refused this video source.") }
        session.addInput(input)
    } catch {
        fail("INPUT_FAILED", "Could not open the video source: \(error.localizedDescription)")
    }
    let output = AVCaptureVideoDataOutput()
    output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
    output.alwaysDiscardsLateVideoFrames = true
    output.setSampleBufferDelegate(grabber, queue: DispatchQueue(label: "atv-capture.frames"))
    guard session.canAddOutput(output) else { fail("OUTPUT_REFUSED", "macOS refused the frame output.") }
    session.addOutput(output)
    session.startRunning()
    return session
}

// ------------------------------------------------------------------ main

let args = CommandLine.arguments
guard args.count >= 2 else { fail("USAGE", "atv-capture list | capture <id> | stream <id>") }
let switchOn = allowScreenCaptureDevices()

switch args[1] {
case "list":
    let wait = arg("--wait", 6)
    let deadline = Date().addingTimeInterval(wait)
    var devices = allDevices()
    while Date() < deadline {
        if devices.contains(where: { describe($0)["apple_tv_like"] as? Bool == true }) { break }
        spin(0.5)
        devices = allDevices()
    }
    emit(["ok": true, "screen_capture_switch": switchOn, "devices": devices.map(describe)])

case "capture":
    guard args.count >= 3 else { fail("USAGE", "atv-capture capture <device-id>") }
    let device = findDevice(args[2], wait: arg("--wait", 8))
    ensureCameraPermission()
    let seconds = arg("--seconds", 3)
    var last: Data?
    var size = (0, 0)
    let started = Date()
    let grabber = FrameGrabber(width: arg("--width", 0), fps: 0) { data, w, h in last = data; size = (w, h) }
    let session = startSession(device, grabber: grabber)
    // wait up to 20 s for the first frame (the AirPlay code prompt may appear), then measure for `seconds`
    let firstDeadline = Date().addingTimeInterval(20)
    while grabber.firstFrameAt == nil && Date() < firstDeadline { spin(0.1) }
    guard let first = grabber.firstFrameAt else {
        session.stopRunning()
        fail("NO_FRAMES", "The video source opened but no picture arrived within 20 seconds.")
    }
    let startCount = grabber.frames
    spin(seconds)
    let measured = grabber.frames - startCount
    session.stopRunning()
    if let out = argString("--out"), let data = last {
        try? data.write(to: URL(fileURLWithPath: out))
    }
    emit(["ok": true, "name": device.localizedName, "first_frame_ms": Int(first.timeIntervalSince(started) * 1000),
          "frames": measured, "fps": Double(measured) / seconds, "width": size.0, "height": size.1,
          "jpeg_bytes": last?.count ?? 0])

case "stream":
    guard args.count >= 3 else { fail("USAGE", "atv-capture stream <device-id>") }
    let device = findDevice(args[2], wait: arg("--wait", 8))
    ensureCameraPermission()
    let out = FileHandle.standardOutput
    let grabber = FrameGrabber(width: arg("--width", 1280), fps: arg("--fps", 10)) { data, _, _ in
        var len = UInt32(data.count).bigEndian
        out.write(Data(bytes: &len, count: 4))
        out.write(data)
    }
    let session = startSession(device, grabber: grabber)
    emit(["ok": true, "streaming": device.localizedName], to: .standardError)
    signal(SIGTERM) { _ in exit(0) }
    signal(SIGPIPE) { _ in exit(0) }
    while session.isRunning { spin(1) }
    fail("STOPPED", "The video source stopped.")

default:
    fail("USAGE", "unknown command \(args[1])")
}
