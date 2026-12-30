//! Opt-in measurements share Windows' monotonic clock with Python's perf_counter_ns.
//! The diagnostic logger is bounded and uses try_send. No file or socket I/O here.
use std::sync::OnceLock;

#[link(name = "kernel32")]
extern "system" {
    fn QueryPerformanceFrequency(frequency: *mut i64) -> i32;
    fn QueryPerformanceCounter(counter: *mut i64) -> i32;
}

static HZ: OnceLock<u64> = OnceLock::new();

pub(crate) fn init() {
    if std::env::var_os("ER_ECHO_AGENT_TIMING").as_deref() != Some(std::ffi::OsStr::new("1")) {
        return;
    }
    let mut hz = 0;
    if unsafe { QueryPerformanceFrequency(&mut hz) } != 0 && hz > 0 {
        let _ = HZ.set(hz as u64);
        log::info!("agent_perf clock_hz={hz}");
    }
}

fn nanos(ticks: u64, hz: u64) -> u64 {
    (u128::from(ticks) * 1_000_000_000 / u128::from(hz)) as u64
}

#[inline]
pub(crate) fn now() -> Option<u64> {
    let hz = *HZ.get()?;
    let mut ticks = 0;
    (unsafe { QueryPerformanceCounter(&mut ticks) } != 0 && ticks >= 0)
        .then(|| nanos(ticks as u64, hz))
}

pub(crate) struct Frame {
    frame: u64,
    start: u64,
    agent_ns: u64,
}

impl Frame {
    pub(crate) fn begin(frame: u64) -> Option<Self> {
        now().map(|start| Self {
            frame,
            start,
            agent_ns: 0,
        })
    }
    pub(crate) fn measured(&mut self, start: Option<u64>) {
        if let Some((before, after)) = start.zip(now()) {
            self.agent_ns = after.saturating_sub(before);
        }
    }
}

impl Drop for Frame {
    fn drop(&mut self) {
        if let Some(end) = now() {
            log::info!(
                "agent_perf frame={} qpc_ns={} tick_ns={} agent_ns={}",
                self.frame,
                self.start,
                end.saturating_sub(self.start),
                self.agent_ns
            );
        }
    }
}

pub(crate) fn request(stage: &str, id: &str) {
    if let Some(at) = now() {
        log::info!("agent_perf stage={stage} request_id={id} qpc_ns={at}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn qpc_matches_integer_nanoseconds_even_after_long_uptime() {
        assert_eq!(nanos(3, 10_000_000), 300);
        assert_eq!(nanos(1, 3), 333_333_333);
        assert_eq!(
            nanos(987_654_321_012_345, 10_000_000),
            98_765_432_101_234_500
        );
        let mut ticks = 0;
        assert_ne!(unsafe { QueryPerformanceCounter(&mut ticks) }, 0);
        assert!(ticks > 0);
    }
}
