// DEVELOPMENT ONLY - never shipped to customers. Independent Remote v2 reference: @kud/androidtv-remote (MIT) sendText().
//   node kud_text_test.mjs <ip> --cert <cert.pem> --key <key.pem> [--text "GOOGLE TV TEST"] [--wait 15]
//   node kud_text_test.mjs --hex "GOOGLE TV TEST" <ime_counter> <field_counter>     (offline: the exact bytes kud's sendText would write)
// Uses the credential the Fleet Controller already stored (paths from `python tools/ime_direct_test.py <ip> --print-paths`). Prints no field text.
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { fileURLToPath } from "node:url"
import { dirname, join } from "node:path"

const ALLOWED = ["GOOGLE TV TEST", "ABCDEF", "abcdef", "123456", "hello world", "test@linesdev.com"]
const args = process.argv.slice(2)

if (args[0] === "--hex") {                                    // offline: same builder as kud/androidtv-remote createRemoteImeBatchEdit
  const require = createRequire(import.meta.url)
  const dir = dirname(fileURLToPath(import.meta.resolve("@kud/androidtv-remote")))
  const protobuf = require(require.resolve("protobufjs", { paths: [dir] }))
  const root = protobuf.loadSync(join(dir, "remotemessage.proto"))
  const RemoteMessage = root.lookupType("remote.RemoteMessage")
  const [, text, ime, field] = args
  const cursor = text.length                                  // kud: start = end = text.length
  const msg = RemoteMessage.create({ remoteImeBatchEdit: { imeCounter: +ime, fieldCounter: +field, editInfo: [{ insert: 1, textFieldStatus: { start: cursor, end: cursor, value: text } }] } })
  console.log(Buffer.from(RemoteMessage.encodeDelimited(msg).finish()).toString("hex"))
  process.exit(0)
}

const opt = (n, d) => { const i = args.indexOf(n); return i >= 0 ? args[i + 1] : d }
const ip = args[0]
const text = opt("--text", "GOOGLE TV TEST")
if (!ip || !opt("--cert") || !opt("--key")) { console.error("usage: node kud_text_test.mjs <ip> --cert <cert.pem> --key <key.pem> [--text T] [--wait 15]"); process.exit(2) }
if (!ALLOWED.includes(text)) { console.error("Only the engineering test texts are allowed: " + ALLOWED.join(", ")); process.exit(2) }
const { createAndroidRemote } = await import("@kud/androidtv-remote")
const remote = createAndroidRemote(ip, { cert: { key: readFileSync(opt("--key"), "utf8"), cert: readFileSync(opt("--cert"), "utf8") } })
remote.on("ready", () => console.log("REFERENCE (kud) REMOTE V2 READY - open the native Google TV Search field now"))
await remote.start()
const wait = Number(opt("--wait", "15"))
await new Promise((r) => setTimeout(r, wait * 1000))
remote.sendText(text)
console.log(`REFERENCE sendText() called (${text.length} characters). LOOK AT THE TELEVISION: did the text appear?  (the library gives no acknowledgement)`)
await new Promise((r) => setTimeout(r, 4000))
remote.stop()
process.exit(0)
