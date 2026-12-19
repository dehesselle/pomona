// SPDX-FileCopyrightText: 2026 René de Hesselle <dehesselle@web.de>
//
// SPDX-License-Identifier: MIT

//! Counting clicks in a row, which winit leaves to its users.
//!
//! A press on the spot of the one before it, with the same button and soon
//! enough after it, counts one more; any other starts over at one. The local
//! system says how soon and how near, so a double-click in the window is one
//! wherever else it would be one here.

use std::time::{Duration, Instant};

/// What still counts as the same spot and the same run of clicks.
#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub interval: Duration,
    /// How far the pointer may have moved, across and down, in pixels.
    pub reach: (f64, f64),
}

impl Limits {
    /// The system's own.
    #[cfg(target_os = "windows")]
    pub fn system(_scale: f64) -> Self {
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::GetDoubleClickTime;
        use windows_sys::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXDOUBLECLK, SM_CYDOUBLECLK};
        // SAFETY: plain queries without arguments to get wrong.
        let (interval, width, height) = unsafe {
            (
                GetDoubleClickTime(),
                GetSystemMetrics(SM_CXDOUBLECLK),
                GetSystemMetrics(SM_CYDOUBLECLK),
            )
        };
        Self {
            interval: Duration::from_millis(interval.into()),
            // A rectangle around the first click.
            reach: (f64::from(width) / 2.0, f64::from(height) / 2.0),
        }
    }

    /// The usual ones: macOS's default interval, and a few points.
    #[cfg(not(target_os = "windows"))]
    pub fn system(scale: f64) -> Self {
        Self {
            interval: Duration::from_millis(500),
            reach: (4.0 * scale, 4.0 * scale),
        }
    }
}

struct Press {
    button: u8,
    position: (f64, f64),
    at: Instant,
    count: u8,
}

/// The clicks so far, as far as the next one needs them.
#[derive(Default)]
pub struct Clicks {
    last: Option<Press>,
    /// The count each held button went down with, by its bit.
    held: Vec<(u8, u8)>,
}

impl Clicks {
    /// A button went down: which click in a row it is.
    pub fn press(&mut self, button: u8, position: (f64, f64), at: Instant, limits: Limits) -> u8 {
        let count = match &self.last {
            Some(last)
                if last.button == button
                    && at.saturating_duration_since(last.at) <= limits.interval
                    && (position.0 - last.position.0).abs() <= limits.reach.0
                    && (position.1 - last.position.1).abs() <= limits.reach.1 =>
            {
                last.count.saturating_add(1)
            }
            _ => 1,
        };
        self.last = Some(Press {
            button,
            position,
            at,
            count,
        });
        self.held.retain(|(held, _)| *held != button);
        self.held.push((button, count));
        count
    }

    /// A button came up: the count of its press, which the release repeats.
    pub fn release(&mut self, button: u8) -> u8 {
        match self.held.iter().position(|(held, _)| *held == button) {
            Some(index) => self.held.remove(index).1,
            None => 1,
        }
    }

    /// Every button is let go at once: the count of the last one pressed. The
    /// next press starts over.
    pub fn release_all(&mut self) -> u8 {
        self.last = None;
        self.held.drain(..).next_back().map_or(1, |(_, count)| count)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LEFT: u8 = 1;
    const RIGHT: u8 = 4;
    const LIMITS: Limits = Limits {
        interval: Duration::from_millis(500),
        reach: (2.0, 2.0),
    };

    fn after(start: Instant, millis: u64) -> Instant {
        start + Duration::from_millis(millis)
    }

    #[test]
    fn quick_presses_on_one_spot_count_up_and_releases_repeat_them() {
        let (mut clicks, start) = (Clicks::default(), Instant::now());
        for (turn, expected) in [1, 2, 3].into_iter().enumerate() {
            let at = after(start, 400 * turn as u64);
            assert_eq!(clicks.press(LEFT, (10.0, 10.0), at, LIMITS), expected);
            assert_eq!(clicks.release(LEFT), expected);
        }
    }

    #[test]
    fn a_late_press_starts_over() {
        let (mut clicks, start) = (Clicks::default(), Instant::now());
        clicks.press(LEFT, (10.0, 10.0), start, LIMITS);
        assert_eq!(clicks.press(LEFT, (10.0, 10.0), after(start, 501), LIMITS), 1);
    }

    #[test]
    fn a_press_elsewhere_starts_over() {
        let (mut clicks, start) = (Clicks::default(), Instant::now());
        clicks.press(LEFT, (10.0, 10.0), start, LIMITS);
        assert_eq!(clicks.press(LEFT, (12.0, 8.0), after(start, 100), LIMITS), 2);
        assert_eq!(clicks.press(LEFT, (12.0, 5.0), after(start, 200), LIMITS), 1);
    }

    #[test]
    fn another_button_starts_over_and_keeps_the_first_one_s_count() {
        let (mut clicks, start) = (Clicks::default(), Instant::now());
        clicks.press(LEFT, (10.0, 10.0), start, LIMITS);
        assert_eq!(clicks.press(LEFT, (10.0, 10.0), after(start, 100), LIMITS), 2);
        assert_eq!(clicks.press(RIGHT, (10.0, 10.0), after(start, 200), LIMITS), 1);
        assert_eq!(clicks.release(LEFT), 2);
        assert_eq!(clicks.release(RIGHT), 1);
        assert_eq!(clicks.press(LEFT, (10.0, 10.0), after(start, 300), LIMITS), 1);
    }

    #[test]
    fn letting_go_of_everything_ends_the_run() {
        let (mut clicks, start) = (Clicks::default(), Instant::now());
        clicks.press(LEFT, (10.0, 10.0), start, LIMITS);
        clicks.press(LEFT, (10.0, 10.0), after(start, 100), LIMITS);
        assert_eq!(clicks.release_all(), 2);
        assert_eq!(clicks.release(LEFT), 1);
        assert_eq!(clicks.press(LEFT, (10.0, 10.0), after(start, 200), LIMITS), 1);
    }
}
