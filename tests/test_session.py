# SPDX-FileCopyrightText: 2026 René de Hesselle <dehesselle@web.de>
#
# SPDX-License-Identifier: MIT

"""A whole session against the fake Mac: sign-in, record layer, replay."""

import hashlib
import socket
import struct
import threading
import time
from pathlib import Path

import fakemac
import pytest
from test_adaptive_replay import CHECKPOINTS

from pomona import messages, stream
from pomona import session as session_module
from pomona.errors import AuthenticationError, EndedAtMacError
from pomona.session import LEFT, MIDDLE, RIGHT, KeyboardSource, connect
from pomona.window import worth_reconnecting

FIXTURE = (Path(__file__).parent / "fixtures" / "adaptive.rfb").read_bytes()
UPDATES = sum(
    isinstance(m, stream.FramebufferUpdate) for m in stream.Parser().feed(FIXTURE)
)


def connect_to(mac: fakemac.FakeMac, **kwargs):
    kwargs.setdefault("user", mac.user)
    kwargs.setdefault("password", mac.password)
    return connect("127.0.0.1", mac.port, timeout=10, **kwargs)


def test_replay_draws_the_recorded_picture_and_arms_on_the_layout():
    mac = fakemac.FakeMac(FIXTURE)
    seen = 0
    done = threading.Event()

    def count(update):
        nonlocal seen
        seen += 1
        if seen == UPDATES:
            done.set()

    with connect_to(mac, on_update=count) as session:
        assert session.server.name == "Fake Mac"
        assert session.server.flags & 0x02
        assert done.wait(30), f"{seen} of {UPDATES} updates"
        assert session.error is None
        assert (
            hashlib.sha256(session.picture.snapshot()).hexdigest() == CHECKPOINTS[196]
        )
        assert (session.layout.width, session.layout.height) == (1440, 900)
    mac.join()

    pixel_format, encodings, arm, request = mac.received[:4]
    assert pixel_format == messages.set_pixel_format()
    assert encodings == messages.set_encodings(messages.ADAPTIVE_ENCODINGS)
    assert arm == messages.auto_framebuffer_update(0, 1440, 900)
    assert request == messages.framebuffer_update_request(False, 0, 0, 1440, 900)


def test_full_quality_draws_zlib_and_keeps_the_cursor():
    from reference import Framebuffer

    recorded = (Path(__file__).parent / "fixtures" / "zlib.rfb").read_bytes()
    replayed = stream.Parser().feed(recorded)
    expected = Framebuffer(1440, 900)
    for message in replayed:
        if isinstance(message, stream.FramebufferUpdate):
            for rect in message.rects:
                expected.draw(rect)
    total = sum(isinstance(m, stream.FramebufferUpdate) for m in replayed)
    mac = fakemac.FakeMac(recorded)
    seen = 0
    done = threading.Event()

    def count(update):
        nonlocal seen
        seen += 1
        if seen == total:
            done.set()

    with connect_to(mac, quality="full", on_update=count) as session:
        assert done.wait(30), f"{seen} of {total} updates"
        assert session.error is None
        assert session.picture.snapshot() == expected.pixels
        assert (session.cursor.width, session.cursor.height) == (28, 40)
        assert session.cursor_position is not None
    mac.join()
    assert mac.received[1] == messages.set_encodings(messages.FULL_ENCODINGS)


def test_a_wrong_password_is_refused():
    mac = fakemac.FakeMac()
    with pytest.raises(AuthenticationError, match="Remote Management"):
        connect_to(mac, password="wrong")
    mac.join()


def test_input_goes_out_in_order_with_the_buttons_swapped():
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.key(0x61, True)
        session.key(0x61, False)
        session.pointer(10, 20, LEFT | RIGHT)
        session.pointer(10, 20, MIDDLE)
        session.scroll(0, 10, 10, 20)
    mac.join()
    assert mac.received[2:] == [
        messages.key_event(0x61, True),
        messages.key_event(0x61, False),
        messages.pointer_event(0x03, 10, 20),
        messages.pointer_event(0x04, 10, 20),
        messages.scroll_wheel(0, 10, 10, 20),
    ]


def wait_until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "waited in vain"
        time.sleep(0.005)


def test_a_notch_goes_out_in_steps_the_mac_draws_one_by_one():
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        started = time.monotonic()
        session.scroll(0, -42, 10, 20)
        wait_until(lambda: len(mac.received) == 6)
        assert time.monotonic() - started >= 3 * session_module.SCROLL_PAUSE
    mac.join()
    assert mac.received[2:6] == [
        messages.scroll_wheel(0, dy, 10, 20) for dy in (-11, -11, -10, -10)
    ]


def test_the_pointer_moves_aside_and_back_after_a_scroll(monkeypatch):
    monkeypatch.setattr(session_module, "SCROLL_PAUSE", 0.001)
    monkeypatch.setattr(session_module, "NUDGES", 4)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.scroll(0, 10, 10, 20)
        wait_until(lambda: len(mac.received) == 7)
        session.scroll(0, 10, 0, 20)
        wait_until(lambda: len(mac.received) == 12)
    mac.join()
    assert mac.received[2:] == [
        messages.scroll_wheel(0, 10, 10, 20),
        *[messages.pointer_event(0, x, 20) for x in (9, 10, 9, 10)],
        messages.scroll_wheel(0, 10, 0, 20),
        *[messages.pointer_event(0, x, 20) for x in (1, 0, 1, 0)],
    ]


def test_the_pointer_is_moved_around_where_it_went_since(monkeypatch):
    monkeypatch.setattr(session_module, "SCROLL_PAUSE", 0.3)
    monkeypatch.setattr(session_module, "NUDGES", 2)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.scroll(0, 10, 10, 20)
        session.pointer(50, 60)
        wait_until(lambda: len(mac.received) == 6)
    mac.join()
    assert mac.received[3:] == [messages.pointer_event(0, x, 60) for x in (50, 49, 50)]


def test_no_move_after_a_scroll_releases_a_button(monkeypatch):
    monkeypatch.setattr(session_module, "SCROLL_PAUSE", 0.001)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.scroll(0, 10, 10, 20)
        session.pointer(10, 20, LEFT, 1)
        session.scroll(0, 10, 10, 20)
        time.sleep(0.2)
    mac.join()
    press = next(i for i, m in enumerate(mac.received) if m[0] == 0x10)
    assert mac.received[press + 1 :] == [messages.scroll_wheel(0, 10, 10, 20)]


def test_notches_in_a_row_share_their_steps(monkeypatch):
    monkeypatch.setattr(session_module, "SCROLL_PAUSE", 0.5)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        for _ in range(3):
            session.scroll(0, 40, 10, 20)
        wait_until(lambda: len(mac.received) == 4)
    mac.join()
    # Closing sends what is left at once.
    assert mac.received[2:] == [
        messages.scroll_wheel(0, dy, 10, 20) for dy in (10, 28, 82)
    ]


def test_a_notch_is_through_before_a_key_a_click_or_another_scroll(monkeypatch):
    monkeypatch.setattr(session_module, "SCROLL_PAUSE", 60)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.scroll(0, 40, 10, 20)
        session.key(0x61, True)
        session.scroll(0, 40, 10, 20)
        session.pointer(10, 20, LEFT)
        session.scroll(0, 40, 10, 20)
        session.scroll(10, 0, 10, 20)
        session.scroll(0, 40, 10, 20)
        session.pointer(11, 20)
    mac.join()
    first, rest = (messages.scroll_wheel(0, dy, 10, 20) for dy in (10, 30))
    assert mac.received[2:] == [
        first,
        rest,
        messages.key_event(0x61, True),
        first,
        rest,
        messages.pointer_event(0x01, 10, 20),
        first,
        rest,
        messages.scroll_wheel(10, 0, 10, 20),
        first,
        # A move does not wait for the scroll.
        messages.pointer_event(0x00, 11, 20),
        rest,
    ]


def test_a_click_goes_out_with_its_count():
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        session.pointer(10, 20, RIGHT, 1)
        session.pointer(10, 20, 0, 1)
        session.pointer(300, 400, LEFT, 2)
        session.pointer(300, 400, 0, 2)
        session.pointer(300, 400, LEFT, 12)
    mac.join()
    assert [mac.click(message) for message in mac.received[2:]] == [
        (0x02, 10, 20, 1),
        (0x00, 10, 20, 1),
        (0x01, 300, 400, 2),
        (0x00, 300, 400, 2),
        # As many as the message can count.
        (0x01, 300, 400, 7),
    ]


def test_a_mac_that_takes_no_click_count_gets_plain_clicks():
    mac = fakemac.FakeMac(commands=fakemac.NO_CLICKS)
    with connect_to(mac) as session:
        session.pointer(10, 20, LEFT, 2)
        session.pointer(10, 20, 0, 2)
    mac.join()
    assert mac.received[2:] == [
        messages.pointer_event(0x01, 10, 20),
        messages.pointer_event(0x00, 10, 20),
    ]


def test_a_mac_without_the_scroll_message_gets_a_wheel_pulse():
    mac = fakemac.FakeMac(commands=fakemac.NO_SCROLL)
    with connect_to(mac) as session:
        session.scroll(0, -30, 10, 20)
    mac.join()
    assert mac.received[2:] == [
        messages.pointer_event(0x08, 10, 20),
        messages.pointer_event(0x00, 10, 20),
    ]


def test_the_session_ends_when_the_mac_hangs_up():
    mac = fakemac.FakeMac(FIXTURE[:5000], hang_up=True)
    session = connect_to(mac)
    assert session.wait(10)
    assert "closed the connection" in str(session.error)
    session.close()
    mac.join()


def test_the_session_ends_when_the_mac_vanishes(monkeypatch):
    # The fake Mac resets the connection with the stream part way out and our
    # arming unread. A client on macOS can miss that reset while it only
    # reads; then only the keepalive probes find the connection dead.
    monkeypatch.setattr(session_module, "KEEPALIVE", (1, 1, 1))
    mac = fakemac.FakeMac(FIXTURE, abort=True)
    session = connect_to(mac)
    assert session._sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
    assert session.wait(15), "the session never found the connection dead"
    assert worth_reconnecting(session.error), repr(session.error)
    session.close()
    mac.join()


def test_a_mac_that_stops_answering_ends_the_session(monkeypatch):
    monkeypatch.setattr(session_module, "SILENCE", 0.5)
    mac = fakemac.FakeMac(fakemac.HEARTBEAT)
    session = connect_to(mac)
    assert session.wait(4), "the session never noticed the silence"
    assert isinstance(session.error, TimeoutError)
    assert worth_reconnecting(session.error)
    session.close()
    mac.join()


def test_silence_from_a_mac_without_heartbeats_is_no_end(monkeypatch):
    monkeypatch.setattr(session_module, "SILENCE", 0.5)
    mac = fakemac.FakeMac()
    with connect_to(mac) as session:
        assert not session.wait(1.5), repr(session.error)
    assert session.error is None
    mac.join()


def test_heartbeats_keep_a_still_session_open(monkeypatch):
    monkeypatch.setattr(session_module, "SILENCE", 1.0)
    mac = fakemac.FakeMac(fakemac.HEARTBEAT, beat=0.2)
    with connect_to(mac) as session:
        assert not session.wait(3), repr(session.error)
    assert session.error is None
    mac.join()


def first_update():
    """The fixture up to the end of its first update."""
    parser, fed = stream.Parser(), 0
    while True:
        parsed = parser.feed(FIXTURE[fed : fed + 1000])
        fed += 1000
        if any(isinstance(m, stream.FramebufferUpdate) for m in parsed):
            return FIXTURE[: fed - parser.pending]


def test_a_session_has_not_ended_while_its_reader_still_draws():
    # The writer finds the connection dead while the reader is still in the
    # middle of what came before: a session following this one must not
    # start on the picture yet.
    mac = fakemac.FakeMac(first_update(), abort=True)
    drawing, release = threading.Event(), threading.Event()

    def hold(_update):
        drawing.set()
        release.wait(10)

    session = connect_to(mac, on_update=hold)
    assert drawing.wait(10)
    for _ in range(200):
        if session.closed:
            break
        session.key(0x61, True)
        threading.Event().wait(0.05)
    assert session.closed, "the writer never found the connection dead"
    assert not session.wait(0.3)
    release.set()
    assert session.wait(10)
    assert isinstance(session.error, OSError)
    session.close()
    mac.join()


def test_closing_ends_the_session_without_an_error():
    mac = fakemac.FakeMac()
    session = connect_to(mac)
    assert not session.wait(0.2)
    session.close()
    mac.join()
    assert session.closed
    assert session.error is None


def test_a_retina_mac_is_asked_once_to_scale_to_the_client():
    from test_layout import record

    body = struct.pack(
        ">HHHHHIIH", 5, 1440, 900, 2880, 1800, 0xFFFFFFFF, 4, 1
    ) + record(2.0, 1.0, 1, (0, 0, 1440, 900), (0, 0, 2880, 1800))
    layout_update = (
        struct.pack(">BxH", 0, 1)
        + struct.pack(">HHHHi", 0, 0, 0, 0, stream.DISPLAY_LAYOUT)
        + struct.pack(">H", len(body))
        + body
    )
    mac = fakemac.FakeMac(layout_update)
    with connect_to(mac) as session:
        for _ in range(100):
            if session.layout is not None:
                break
            threading.Event().wait(0.05)
        assert (session.picture.width, session.picture.height) == (2880, 1800)
        session.set_client_scale(1.25)
        session.set_client_scale(1.25)
    mac.join()
    assert mac.received[2:] == [
        messages.auto_framebuffer_update(0, 2880, 1800),
        messages.framebuffer_update_request(False, 0, 0, 2880, 1800),
        messages.set_server_scaling(0.625),
    ]


def test_a_session_the_mac_s_user_ends_says_so():
    mac = fakemac.FakeMac(bytes.fromhex("1400000400010001"), hang_up=True)
    session = connect_to(mac)
    assert session.wait(10)
    assert isinstance(session.error, EndedAtMacError)
    session.close()
    mac.join()


def test_a_drag_on_the_mac_does_not_end_the_session():
    drag = bytes([0x20, 0, 0, 0]) + struct.pack(">III", 0, 0, 3000) + bytes(3000)
    mac = fakemac.FakeMac(drag + first_update())
    updated = threading.Event()
    with connect_to(mac, on_update=lambda _update: updated.set()) as session:
        assert updated.wait(10), repr(session.error)
        assert session.error is None
    mac.join()


def test_the_mac_s_keyboard_source_is_kept():
    name = b"com.apple.keylayout.German"
    body = struct.pack(">HIH", 1, 1, len(name)) + name
    update = (
        struct.pack(">BxH", 0, 1)
        + struct.pack(">HHHHi", 0, 0, 0, 0, stream.KEYBOARD_SOURCE)
        + struct.pack(">H", len(body))
        + body
    )
    mac = fakemac.FakeMac(update)
    with connect_to(mac) as session:
        for _ in range(100):
            if session.keyboard_source is not None:
                break
            threading.Event().wait(0.05)
    mac.join()
    assert session.keyboard_source == KeyboardSource("com.apple.keylayout.German", True)
