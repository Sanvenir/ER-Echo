//! Invoked in a dedicated test process by tests/agent_native_loop.py.
//! Real v2 link, snapshots, grants, requests and receipts. Only the world is synthetic.
use super::*;
use eldenring::cs::{BlockId, FieldInsSelector};
use std::time::Duration;

#[test]
#[ignore = "run python -B tests/agent_native_loop.py"]
fn recall() {
    let cfg = Settings {
        port: std::env::var("ECHO_TEST_PORT").unwrap().parse().unwrap(),
        directory: std::env::var_os("ECHO_TEST_DIR").unwrap().into(),
        slots: vec![2],
        perception: "shared".into(),
    };
    let fixtures: Value =
        serde_json::from_str(include_str!("../../../tests/fixtures/agent/v1.json")).unwrap();
    let frames = &fixtures["frames"];
    let mut s = Session {
        world: 1,
        ..Default::default()
    };
    for row in frames["high"]["frame"]["party"].as_array().unwrap() {
        let target: Target = serde_json::from_value(row["target"].clone()).unwrap();
        s.actors.push(Actor {
            handle: Spawn(
                Handle {
                    selector: FieldInsSelector(target.slot as u32),
                    block_id: BlockId(1),
                },
                target.slot,
            ),
            target,
            hp: row["hp"].as_i64().unwrap() as i32,
            pos: None,
        });
    }
    agent_link::start(format!("127.0.0.1:{}", cfg.port), cfg.directory.clone());
    let start = Instant::now();
    let mut active_at = None;
    let mut issued = None;
    let mut done = false;
    loop {
        std::thread::sleep(Duration::from_millis(50));
        let now = start.elapsed().as_millis() as u64;
        assert!(now < 15000, "timed out waiting for role");
        let Some(link) = agent_link::poll() else {
            continue;
        };
        if s.id.is_empty() {
            s.id = link.session_id.clone();
        }
        assert_eq!(link.session_id, s.id);
        if done && !link.active {
            break;
        }
        let control = if link.active { "ready" } else { "inactive" };
        if s.control != control {
            s.control = control;
            s.control_seq += 1;
            s.event(now, "control_changed", None, None);
        }
        let low = link.active && now >= *active_at.get_or_insert(now) + 750;
        for msg in link.messages {
            s.command(msg, &cfg, now, |s, a, t| {
                assert!(
                    issued.is_none() && low && t.slot == 2 && a.mode.as_deref() == Some("recall")
                );
                issued = Some(now);
                s.tasks.insert(
                    t.slot,
                    Task {
                        target: t.clone(),
                        handle: s.actors[1].handle,
                        id: a.request_id.clone(),
                        gesture: None,
                        deadline: a.context.sample_ms + a.ttl_ms,
                        start_pos: None,
                        focus: None,
                        position: None,
                        scout: None,
                        cast: None,
                    },
                );
                ("accepted", "queued")
            });
        }
        if let Some(task) = s.tasks.remove(&2) {
            let elapsed = now - issued.unwrap();
            assert!(now < task.deadline);
            if elapsed >= 600 {
                s.report(&task, ("completed", "arrived"), now);
                done = true;
            } else {
                if elapsed >= 150 {
                    s.report(&task, ("running", "moving"), now);
                }
                s.tasks.insert(2, task);
            }
        }
        let name = if done {
            "arrived"
        } else if low {
            "low"
        } else {
            "high"
        };
        let frame = &frames[name]["frame"];
        let player = frame["player"].clone();
        s.player_health(player["hp"].as_i64().unwrap() as i32, 1000, now);
        let mut party = frame["party"].as_array().unwrap().clone();
        party[1]["task_id"] = json!(s.tasks.get(&2).map(|t| &t.id));
        s.publish(&cfg, now, player, party, vec![], true);
    }
    assert_eq!(s.records.len(), 1);
    assert_eq!(s.records.values().next().unwrap().revision, 3);
}
