use std::collections::{HashMap, HashSet};
use std::env;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use herdr_quota::cache::RetainedState;
use herdr_quota::format::{quota_line, render_ansi_line};
use herdr_quota::quota::{fetch_shared, retain_windows, Provider, QuotaValue};
use herdr_quota::tui::RawTerminal;
use herdr_quota::util::now_secs;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum TaskId {
    Provider(Provider),
}

enum TaskResult {
    Provider(Provider, QuotaValue),
}

fn task_interval(id: TaskId) -> Duration {
    match id {
        TaskId::Provider(p) => Duration::from_secs_f64(p.poll_interval_secs()),
    }
}

fn spawn_task(id: TaskId, force: bool, tx: mpsc::Sender<TaskResult>) {
    thread::spawn(move || {
        let res = match id {
            TaskId::Provider(p) => TaskResult::Provider(p, fetch_shared(p, force)),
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
    let task_ids: Vec<TaskId> = Provider::ALL.into_iter().map(TaskId::Provider).collect();

    let mut values = HashMap::new();
    let mut pending: HashSet<TaskId> = HashSet::new();
    let mut deadlines: HashMap<TaskId, Instant> = HashMap::new();
    let mut history: HashMap<Provider, RetainedState> = HashMap::new();
    let mut force_refresh: HashSet<TaskId> = HashSet::new();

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
                    values.insert(p, retained);
                }
            }
        }

        let (_, w) = term.size();
        let line = render_ansi_line(&quota_line(&values, w), use_colors);
        term.draw(&[line]);

        if let Some(key) = term.poll_key(500) {
            match key {
                27 | b'q' | 3 => return,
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
