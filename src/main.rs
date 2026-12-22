use std::collections::{HashMap, HashSet};
use std::env;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use herdr_quota::cache::RetainedState;
use herdr_quota::format::{quota_line, render_ansi_line, status_line, DashboardValues};
use herdr_quota::overview;
use herdr_quota::quota::{fetch_shared, retain_windows, Provider, QuotaValue};
use herdr_quota::tui::RawTerminal;
use herdr_quota::util::now_secs;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum TaskId {
    Provider(Provider),
    System,
}

enum TaskResult {
    Provider(Provider, QuotaValue),
    System(Vec<(String, String)>),
}

fn task_interval(id: TaskId) -> Duration {
    match id {
        TaskId::Provider(p) => Duration::from_secs_f64(p.poll_interval_secs()),
        TaskId::System => Duration::from_secs(15),
    }
}

fn spawn_task(id: TaskId, force: bool, tx: mpsc::Sender<TaskResult>) {
    thread::spawn(move || {
        let res = match id {
            TaskId::Provider(p) => TaskResult::Provider(p, fetch_shared(p, force)),
            TaskId::System => TaskResult::System(overview::snapshot()),
        };
        let _ = tx.send(res);
    });
}

fn run_once() {
    let mut handles = Vec::new();
    for provider in Provider::ALL {
        handles.push((
            provider,
            thread::spawn(move || fetch_shared(provider, true)),
        ));
    }
    let mut values = HashMap::new();
    for (provider, handle) in handles {
        let data = handle
            .join()
            .unwrap_or_else(|_| QuotaValue::Message("n/a".to_string()));
        println!("{} {:?}", provider.display_name(), data);
        values.insert(provider, data);
    }
    println!("{}", quota_line(&values, 240));
}

fn run_dashboard() {
    let Ok(term) = RawTerminal::enter() else {
        return;
    };
    let use_colors = term.supports_color();

    let (tx, rx) = mpsc::channel::<TaskResult>();
    let mut task_ids: Vec<TaskId> = Provider::ALL.into_iter().map(TaskId::Provider).collect();
    task_ids.push(TaskId::System);

    let mut values = DashboardValues::default();
    let mut pending: HashSet<TaskId> = HashSet::new();
    let mut deadlines: HashMap<TaskId, Instant> = HashMap::new();
    let mut history: HashMap<Provider, RetainedState> = HashMap::new();
    let mut force_refresh: HashSet<TaskId> = HashSet::new();
    let mut page: usize = 0;

    loop {
        let now = Instant::now();
        for &id in &task_ids {
            if !pending.contains(&id) && deadlines.get(&id).map(|&d| now >= d).unwrap_or(true) {
                let force = force_refresh.remove(&id);
                pending.insert(id);
                deadlines.insert(id, now + task_interval(id));
                spawn_task(id, force, tx.clone());
            }
        }

        while let Ok(res) = rx.try_recv() {
            match res {
                TaskResult::Provider(p, val) => {
                    pending.remove(&TaskId::Provider(p));
                    let (retained, next_state) =
                        retain_windows(history.get(&p), val, now_secs(), None);
                    history.insert(p, next_state);
                    values.providers.insert(p, retained);
                }
                TaskResult::System(rows) => {
                    pending.remove(&TaskId::System);
                    values.system = rows;
                }
            }
        }

        let (h, w) = term.size();
        let top = quota_line(&values.providers, w);
        let status = status_line(&values, w);
        let raw_lines: Vec<String> = if h <= 1 {
            if page % 2 == 0 {
                vec![top]
            } else {
                vec![status]
            }
        } else {
            vec![top, status]
        };
        let rendered: Vec<String> = raw_lines
            .iter()
            .map(|l| render_ansi_line(l, use_colors))
            .collect();
        term.draw(&rendered);

        if let Some(key) = term.poll_key(500) {
            match key {
                27 | b'q' | 3 => return,
                b't' => page = page.wrapping_add(1),
                b'r' => {
                    for p in Provider::ALL {
                        force_refresh.insert(TaskId::Provider(p));
                    }
                    deadlines.retain(|k, _| pending.contains(k));
                }
                _ => {}
            }
        }
    }
}

fn main() {
    if env::args().any(|a| a == "--once") {
        run_once();
    } else {
        run_dashboard();
    }
}
