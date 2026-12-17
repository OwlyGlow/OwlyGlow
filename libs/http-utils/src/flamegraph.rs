//! CPU flamegraphs from a pprof report.
//!
//! OwlyGlow: pprof's own `flamegraph` feature depends on inferno 0.11, whose
//! quick-xml 0.26 has known vulnerabilities (RUSTSEC-2026-0194/0195), and pprof
//! has not been released since. This draws the same flamegraph with inferno 0.12:
//! the folded stacks are built exactly as pprof 0.14 builds them.

use std::fmt::Write as _;

use inferno::flamegraph;

/// Writes `report` as an SVG flamegraph to `writer`. An empty report writes nothing,
/// as pprof did.
pub fn write_cpu_flamegraph<W: std::io::Write>(
    report: &pprof::Report,
    writer: W,
) -> anyhow::Result<()> {
    let lines: Vec<String> = report
        .data
        .iter()
        .map(|(frames, count)| {
            let mut line = frames.thread_name_or_id();
            line.push(';');
            for frame in frames.frames.iter().rev() {
                for symbol in frame.iter().rev() {
                    write!(&mut line, "{symbol};").expect("writing to a String cannot fail");
                }
            }
            line.pop();
            write!(&mut line, " {count}").expect("writing to a String cannot fail");
            line
        })
        .collect();
    if !lines.is_empty() {
        flamegraph::from_lines(
            &mut flamegraph::Options::default(),
            lines.iter().map(String::as_str),
            writer,
        )?;
    }
    Ok(())
}
