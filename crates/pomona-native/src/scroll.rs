// SPDX-FileCopyrightText: 2026 René de Hesselle <dehesselle@web.de>
//
// SPDX-License-Identifier: MIT

//! Scrolling as the Mac takes it: in whole points, and along one axis at a
//! time.
//!
//! A touchpad's swipe is rarely straight, and the Mac picks an axis for each
//! scroll by itself: a sideways swipe would step up and down whenever its
//! smaller part is the larger for a moment. So a run of scrolls keeps the axis
//! it starts on, and what comes on the other is dropped until it pauses.

use std::time::{Duration, Instant};

/// A pause this long ends a run.
const PAUSE: Duration = Duration::from_millis(150);
/// How many points a run gathers before its axis is decided. Windows reports
/// the two axes of a touchpad's swipe one after the other, so the first point
/// alone could be the smaller one. A notch of a wheel is far more.
const DECIDED_BY: f64 = 4.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Axis {
    Across,
    Down,
}

#[derive(Default)]
pub struct Scroll {
    /// Points not sent yet, across and down.
    pending: (f64, f64),
    /// The axis of the run going on, once decided.
    axis: Option<Axis>,
    last: Option<Instant>,
}

impl Scroll {
    /// Add a scroll of `dx`, `dy` points: the whole points to send now, if
    /// any. The rest waits for the next.
    pub fn add(&mut self, dx: f64, dy: f64, at: Instant) -> Option<(i32, i32)> {
        if self.last.is_none_or(|last| at.saturating_duration_since(last) >= PAUSE) {
            self.axis = None;
        }
        self.last = Some(at);
        self.pending.0 += dx;
        self.pending.1 += dy;
        let (across, down) = (self.pending.0.abs(), self.pending.1.abs());
        if self.axis.is_none() && across + down >= DECIDED_BY {
            self.axis = Some(if across > down { Axis::Across } else { Axis::Down });
        }
        let whole = match self.axis? {
            Axis::Across => {
                self.pending.1 = 0.0;
                (self.pending.0.trunc(), 0.0)
            }
            Axis::Down => {
                self.pending.0 = 0.0;
                (0.0, self.pending.1.trunc())
            }
        };
        self.pending.0 -= whole.0;
        self.pending.1 -= whole.1;
        (whole != (0.0, 0.0)).then_some((whole.0 as i32, whole.1 as i32))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Scrolls `apart` milliseconds from each other, and what is sent of each.
    fn run(scroll: &mut Scroll, start: Instant, apart: u64, scrolls: &[(f64, f64)]) -> Vec<Option<(i32, i32)>> {
        scrolls
            .iter()
            .enumerate()
            .map(|(turn, (dx, dy))| scroll.add(*dx, *dy, start + Duration::from_millis(apart * turn as u64)))
            .collect()
    }

    #[test]
    fn a_wheel_s_notch_goes_out_at_once() {
        let sent = run(&mut Scroll::default(), Instant::now(), 10, &[(0.0, 40.0), (0.0, -40.0)]);
        assert_eq!(sent, [Some((0, 40)), Some((0, -40))]);
    }

    #[test]
    fn a_sideways_swipe_stays_sideways() {
        // The third moves more down than across.
        let swipe = [(6.0, 1.0), (5.5, -2.0), (1.0, 7.0), (6.0, 0.0)];
        let sent = run(&mut Scroll::default(), Instant::now(), 10, &swipe);
        assert_eq!(sent, [Some((6, 0)), Some((5, 0)), Some((1, 0)), Some((6, 0))]);
    }

    #[test]
    fn the_smaller_axis_coming_first_does_not_decide() {
        // As Windows reports a swipe: one axis at a time.
        let swipe = [(0.0, 1.0), (5.0, 0.0), (0.0, 2.0), (5.0, 0.0)];
        let sent = run(&mut Scroll::default(), Instant::now(), 5, &swipe);
        assert_eq!(sent, [None, Some((5, 0)), None, Some((5, 0))]);
    }

    #[test]
    fn a_pause_frees_the_axis() {
        let (mut scroll, start) = (Scroll::default(), Instant::now());
        assert_eq!(scroll.add(10.0, 0.0, start), Some((10, 0)));
        let soon = start + PAUSE - Duration::from_millis(1);
        assert_eq!(scroll.add(0.0, 10.0, soon), None);
        assert_eq!(scroll.add(0.0, 10.0, soon + PAUSE), Some((0, 10)));
    }

    #[test]
    fn slow_scrolls_add_up_across_pauses() {
        let sent = run(&mut Scroll::default(), Instant::now(), 400, &[(0.0, 1.5); 4]);
        assert_eq!(sent, [None, None, Some((0, 4)), None]);
        let sent = run(&mut Scroll::default(), Instant::now(), 10, &[(0.0, 1.5); 5]);
        assert_eq!(sent, [None, None, Some((0, 4)), Some((0, 2)), Some((0, 1))]);
    }
}
