# Operations

This document describes how a Pomona session behaves while it runs: its traffic, its
pacing, how it ends, and what to do when it fails.

## Traffic

- **One TCP connection** to the Mac's port 5900, and no listening sockets.
- **Adaptive quality** carried 2.5 Mbit/s for a constantly scrolling Terminal at 1440×900,
  and nothing while the screen is still. zlib and ZRLE carried ten times as much
  ([measurements.md](measurements.md)).
- **On a slow link** the Mac sends its coarse picture first and holds the refinement
  until the motion stops, so text sharpens a moment after scrolling ends.
- **Signing in** takes about half a second of CPU for the key exchange, plus a few round
  trips.

## Pacing

The Mac pushes every change unasked, as fast as it captures it (push interval 0, what
Apple's viewer asks for), and holds updates while its socket is backed up. The session's
reader drains the socket all the time, so the pace is set by the link.

`--push-interval` (or `push_interval_us`) caps the rate: 33,333 is about 30 updates a
second. Use it when the client cannot keep up. At interval 0, a client slower than the
Mac's capture has its keys and clicks wait until the screen stops changing, because the
Mac reads nothing while it writes ([protocol.md](protocol.md#what-arming-does)). The cost
of an interval is that a moving window arrives in strips captured at different moments.

## The window

- **Frames follow changes.** A still screen draws nothing. A change wakes the window,
  which uploads every rectangle changed since the last frame and draws once, so it
  draws fewer frames than the Mac sends updates: a moving window comes as strips
  milliseconds apart, and one frame takes them all. Drawing never holds up reading.
- **The Mac sends the window's size.** Pomona asks the Mac to scale its screen down to
  the window's size before sending it, so the picture is drawn pixel for pixel and a
  small window costs less traffic. Each resize asks again once the window has kept its
  size for 0.3 s, and the Mac answers with a new layout and a whole screen. Where the
  Mac rounds its picture a pixel or two off the window's size, the window snaps to the
  picture. Live, a 1440×900 Mac on a 1024×768 screen was asked for 0.64 and sent
  922×576; dragged smaller, 0.4311 and 621×388.
- **The window keeps the Mac's shape.** On Windows its edges follow the shape while
  you drag; elsewhere it is put back into shape after the drag. It grows no larger than
  the Mac's screen, and has no maximize button: a screen of another shape would need
  borders.
- **Without a GPU**, wgpu draws with the system's software renderer (WARP on Windows,
  Mesa's lavapipe for Vulkan or llvmpipe for OpenGL on Linux). On a Windows VM at
  1024×768 it showed a 1440×900 Mac scaled to fit, live
  ([measurements.md](measurements.md#pomona-live)).
- **Input goes out as it happens.** Keys and clicks go out at once; pointer moves go out
  once for each pass of the window's loop, the last position only. Clicks land where the
  pointer is on the picture, through the window's scaling; over the letterbox they land
  on the picture's nearest edge.
- **A double-click is the client's.** Pomona counts clicks by the double-click time and
  distance set in Windows, or 500 ms and four points elsewhere, and tells the Mac the
  count. The Mac's own setting does not matter.
- **A held key repeats** at the local keyboard's rate, each repeat a release and a press,
  because the Mac repeats nothing itself.
- **Losing the focus releases** every key and button held, for the Mac too: a key held
  while switching away would otherwise stay down on the Mac.
- **Scrolling keeps to one axis** from its start until it pauses for 150 ms, so a swipe on
  a touchpad runs straight. Scrolling diagonally moves one way only.
- **A wheel notch** scrolls 40 points, three lines in TextEdit, in four parts over 60 ms.
  The pointer on the Mac then moves a point aside and back for a third of a second.
  Without both, a Mac could show a single notch only together with the next one
  ([protocol.md](protocol.md#a-lone-change-can-come-late)). On X11, a notch sent as
  a button press through the XTEST extension, as xdotool sends it, scrolls twice:
  winit counts the button and the scroll the X server emulates from it.

## The pasteboard

- **From the Mac:** the Mac says when its pasteboard changes, and Pomona fetches it at
  once. The Mac sends every flavor of everything copied, so copying an image sends
  megabytes even though only text is kept; Pomona inflates only as far as the text.
- **To the Mac:** the local pasteboard is read when the window gets the focus, and sent
  if it changed. Text copied locally while the window is in front goes over the next
  time it gets the focus.
- **No echo:** the Mac reports text it was given as its own change. Pomona remembers the
  text last exchanged either way and does not send it back.
- **Only text.** Images, files and rich text stay where they were copied.

## Reconnecting

When the connection drops while a window is open, the window keeps the last picture and
the command signs in again: after 1, 2, 5, 10 and 20 seconds, then every 30, each
attempt logged as a warning. The new session draws on the same window, its decoders
started afresh; a decoder carrying the old session's state garbled the picture.
Reconnecting stops when the Mac refuses the sign-in or the window is closed. A session
the Mac's user ended is not followed.

## How a session ends

- **`close()`** sends what was already queued, then hangs up. `error` stays None.
  Closing the window does the same.
- **The Mac's user ends the session:** the Mac says so (`MiscStatus` 1) and hangs up;
  `error` is an `EndedAtMacError`, and the window closes.
- **The Mac hangs up** otherwise: `error` says the Mac closed the connection. With a
  window, the command reconnects.
- **A user logs in or out at the Mac** (`MiscStatus` 17, logged): the Mac either moves
  the session to the new user's screen, which arrives as a layout and is armed again,
  or closes the connection, and the command reconnects.
- **The connection fails**: `error` holds the `OSError`. With a window, the command
  reconnects.
- **The connection dies without word**, the Mac gone from the network or a reset lost
  on the way: TCP keepalive probes it after 10 s without traffic, every 5 s, and the
  third unanswered probe, or the Mac's answer that the connection is gone, ends the
  session with an `OSError` within about 25 s. The Mac's kernel answers them, so a busy
  Mac does too.
- **The Mac stops answering**: the Mac sends a heartbeat every two seconds while it has
  nothing else to send. Once a session has seen one, 20 s without a byte end it with a
  `TimeoutError`, and the command reconnects. This is what notices a dead Mac behind an
  ssh forward, where the keepalive probes are answered by the ssh at this end, and a
  Screen Sharing that hangs while the Mac's kernel still answers.
- **The stream cannot be read**: an unknown message, an unknown encoding, a record that
  fails its integrity check, or a second rekey end the session with a `ProtocolError`,
  because nothing after them can be trusted.
- **A zlib or ZRLE rectangle that does not inflate** ends it with a `ProtocolError`:
  every rectangle is inflated on what the ones before it left, so the rest of the
  picture is lost with it.
- **Any other rectangle that does not decode** does not end it: the stream's framing is
  intact, the picture keeps what was drawn, and the next update paints over the gap. A
  pointer shape that does not decode leaves the old shape. Both are logged as warnings.

## Troubleshooting

**"the Mac refused the sign-in".** A wrong password, or an account that may not use
Remote Management: the Mac answers both the same way. Remote Management's default "All
users" refuses valid accounts. Add the account to the list with at least Observe and
Control, in System Settings → General → Sharing → Remote Management (ⓘ), or over ssh:

```sh
sudo /System/Library/CoreServices/RemoteManagement/ARDAgent.app/Contents/Resources/kickstart \
  -configure -access -on -users <account> -privs -all -restart -agent
```

**"not a Mac: the server speaks ..."** The port is not a Mac's Screen Sharing, or the
forward points elsewhere.

**"the Mac offers no sign-in Pomona speaks".** The Mac's security types lack 30. A
Remote Management preference can reduce the list to one type.

**Signed in, but no picture.** The first picture follows the first display layout. If
none comes, check the Mac's own log, over ssh on the Mac (the full path, since zsh's
`log` builtin shadows it):

```sh
/usr/bin/log show --last 10m --style compact --predicate 'process CONTAINS[c] "screenshar"'
```

**Low update rates.** Compare over the same path only: every ssh hop adds latency, and
the Mac paces itself by how fast its socket drains ([measurements.md](measurements.md)).

**The Windows key opens the Start menu.** Pomona could not install its keyboard hook;
the window works, but Windows keeps its keys.

**"no graphics adapter can draw to the window", or "the window cannot be drawn to".**
Pomona found no D3D12 (Windows), Metal (macOS) or Vulkan or OpenGL (Linux) device for
the window. On Windows, a process without a desktop cannot draw: an ssh session runs in
session 0, which has none. Run Pomona in a desktop session.

On Linux, the window needs an X11 or Wayland session and, loaded when it opens,
libxkbcommon (with libxkbcommon-x11 on X11) and either a Vulkan loader with a driver or
libEGL with Mesa. Without a GPU, Mesa's software drivers draw: on Debian and Ubuntu,
`libvulkan1 mesa-vulkan-drivers` or `libegl1 libgl1-mesa-dri`.
