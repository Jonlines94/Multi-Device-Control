"""Streaming-device providers (Apple TV, Android TV / Google TV).

The rest of the application talks to `BaseStreamingDevice` and to generic commands
(`send_key("HOME")`); only a provider knows how HOME is transmitted on its platform.
"""
