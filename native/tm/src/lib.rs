use pyo3::prelude::*;
use std::collections::HashMap;

/// SequenceMatcher.quick_ratio counts the intersection of character multisets.
/// Keep scan order: equal bounds participate in a stable, budgeted selection.
#[pyfunction]
fn bounds(
    py: Python<'_>,
    query: String,
    rows: Vec<(usize, String)>,
    cutoff: f64,
) -> Vec<(f64, usize)> {
    py.detach(move || {
        let mut ascii = [0usize; 128];
        let mut other = HashMap::new();
        let mut length = 0;
        for ch in query.chars() {
            length += 1;
            if ch.is_ascii() {
                ascii[ch as usize] += 1;
            } else {
                *other.entry(ch).or_insert(0usize) += 1;
            }
        }

        let mut hits = Vec::new();
        for (pos, text) in rows {
            if text == query {
                continue;
            }
            let mut remaining = ascii;
            let mut rest = other.clone();
            let mut matches = 0usize;
            let mut total = length;
            for ch in text.chars() {
                total += 1;
                let count = if ch.is_ascii() {
                    &mut remaining[ch as usize]
                } else if let Some(count) = rest.get_mut(&ch) {
                    count
                } else {
                    continue;
                };
                if *count > 0 {
                    *count -= 1;
                    matches += 1;
                }
            }
            // Equal strings were skipped, so at least one input is nonempty.
            let bound = 2.0 * matches as f64 / total as f64;
            if bound >= cutoff {
                hits.push((bound, pos));
            }
        }
        hits
    })
}

#[pymodule]
fn folith_tm_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Scorer>()?;
    m.add_function(wrap_pyfunction!(bounds, m)?)
}

/// Query is always sequence B. Reuse Python's index, including its autojunk policy.
/// Targets SequenceMatcher(None, ...), with no explicit junk predicate.
#[pyclass]
struct Scorer {
    query: Vec<char>,
    positions: HashMap<char, Vec<usize>>,
}

#[pymethods]
impl Scorer {
    #[new]
    fn new(query: &str, positions: HashMap<char, Vec<usize>>) -> Self {
        Self {
            query: query.chars().collect(),
            positions,
        }
    }

    fn ratio(&self, py: Python<'_>, candidate: String) -> f64 {
        py.detach(|| self.score(&candidate.chars().collect::<Vec<_>>()))
    }
}

impl Scorer {
    fn score(&self, a: &[char]) -> f64 {
        let b = &self.query;
        let total = a.len() + b.len();
        if total == 0 {
            return 1.0;
        }
        let mut matched = 0;
        let mut regions = vec![(0, a.len(), 0, b.len())];
        let mut runs = vec![(0usize, 0usize); b.len() + 1];
        while let Some((lo, hi, left, right)) = regions.pop() {
            let (mut x, mut y, mut size) = (lo, left, 0);
            runs[left..=right].fill((0, 0));
            for i in lo..hi {
                let Some(js) = self.positions.get(&a[i]) else {
                    continue;
                };
                // Descend to read the previous row in place. On ties choose
                // earliest candidate start, then earliest query start.
                for &j in js.iter().rev() {
                    if j < left {
                        break;
                    }
                    if j >= right {
                        continue;
                    }
                    let (row, length) = runs[j];
                    let k = if row == i { length + 1 } else { 1 };
                    runs[j + 1] = (i + 1, k);
                    if k > size || (k == size && (i + 1 - k, j + 1 - k) < (x, y)) {
                        (x, y, size) = (i + 1 - k, j + 1 - k, k);
                    }
                }
            }
            // Popular characters cannot anchor a block, but can extend it,
            // including a shared prefix when no anchor was found.
            while x > lo && y > left && a[x - 1] == b[y - 1] {
                x -= 1;
                y -= 1;
                size += 1;
            }
            while x + size < hi && y + size < right && a[x + size] == b[y + size] {
                size += 1;
            }
            if size == 0 {
                continue;
            }
            matched += size;
            if lo < x && left < y {
                regions.push((lo, x, left, y));
            }
            if x + size < hi && y + size < right {
                regions.push((x + size, hi, y + size, right));
            }
        }
        2.0 * matched as f64 / total as f64
    }
}
