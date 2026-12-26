mod coder;
mod deck;
mod delivery;
mod fleet;
mod paths;
mod review;
mod rework;
use axum::{
    extract::{DefaultBodyLimit, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use deadpool_postgres::{Manager, Pool};
use serde::Deserialize;
use serde_json::{json, Value as V};
use sha2::{Digest, Sha256};
use std::sync::Arc;
use tokio_postgres::config::SslMode;
use uuid::Uuid;

#[derive(Deserialize)]
struct Identity {
    actor: String,
    projects: Vec<String>,
    read_only: bool,
    #[serde(default)]
    may_decide: bool,
    #[serde(default)]
    auto_scope: bool,
    #[serde(default)]
    review_only: bool,
    token: String,
}
#[derive(Clone)]
struct App {
    db: Pool,
    users: Arc<Vec<Identity>>,
}
impl Identity {
    fn allows(&self, p: &str) -> bool {
        self.projects.iter().any(|x| x == "*" || x == p)
    }
}
#[tokio::main]
async fn main() {
    let env = |key| std::env::var(key).expect("missing setting");
    let users: Vec<Identity> =
        serde_json::from_str(&env("IDENTITIES")).unwrap_or_else(|_| panic!("invalid identities"));
    for (i, u) in users.iter().enumerate() {
        assert!(
            u.token.len() >= 32
                && !u.actor.is_empty()
                && !matches!(
                    u.actor.as_str(),
                    "frello-review" | "frello-rework" | "frello-code"
                )
                && users[..i]
                    .iter()
                    .all(|other| other.token != u.token && other.actor != u.actor)
        );
    }
    let mut cfg = tokio_postgres::Config::new();
    cfg.port(std::env::var("PGPORT").map_or(5432, |v| v.parse().expect("Invalid PGPORT")))
        .host(env("PGHOST"))
        .user(env("PGUSER"))
        .dbname(env("PGDATABASE"))
        .password(env("PGPASSWORD"))
        .ssl_mode(SslMode::Require)
        .connect_timeout(std::time::Duration::from_secs(5));
    let tls = native_tls::TlsConnector::builder()
        .disable_built_in_roots(true)
        .add_root_certificate(native_tls::Certificate::from_pem(env("PG_CA").as_bytes()).unwrap())
        .build()
        .unwrap();
    let db = Pool::builder(Manager::new(
        cfg,
        postgres_native_tls::MakeTlsConnector::new(tls),
    ))
    .max_size(5)
    .build()
    .unwrap();
    db.get()
        .await
        .unwrap()
        .batch_execute(include_str!("schema.sql"))
        .await
        .unwrap();
    review::start(db.clone());
    let app = Router::new()
        .route("/mcp", post(rpc))
        .route("/ready", get(ready))
        .layer(DefaultBodyLimit::max(2097152))
        .with_state(App {
            db,
            users: Arc::new(users),
        });
    axum::serve(
        tokio::net::TcpListener::bind(
            std::env::var("FRELLO_LISTEN").unwrap_or_else(|_| "0.0.0.0:8080".into()),
        )
        .await
        .unwrap(),
        app,
    )
    .await
    .unwrap();
}
async fn ready(State(app): State<App>) -> StatusCode {
    if let Ok(c) = app.db.get().await {
        if c.simple_query("select 1").await.is_ok() {
            return StatusCode::OK;
        }
    }
    StatusCode::SERVICE_UNAVAILABLE
}
fn tools(ro: bool, may_decide: bool) -> Vec<V> {
    let mut out = vec![];
    let mut add = |name: &str, description: &str, fields: &str, required: &str| {
        let mut props = json!({});
        for k in fields.split_whitespace() {
            props[k] = deck::schema(k).unwrap_or_else(|| match k {
                "revision" | "limit" => json!({"type":"integer","minimum":1}),
                "threads" | "options" | "plan" => json!({"type":"array","items":{"type":"string"}}),
                "ready_only" | "pass" => json!({"type":"boolean"}),
                _ => json!({"type":"string"}),
            });
        }
        out.push(json!({"name":format!("cassette_{name}"),"description":description,"inputSchema":{"type":"object","properties":props,"additionalProperties":false,"required":required.split_whitespace().collect::<Vec<_>>()}}));
    };
    add(
        "list",
        "Accessible cards in ID order, optional project and exclusive cursor (max 100). Use ready_only=true for available work. Rank by priority_score.",
        "project after limit ready_only",
        "",
    );
    add("get", "Full card with evidence and history.", "id", "id");
    if !ro && may_decide {
        add(
            "reserve_delivery",
            "Reserve one local T3 send for the current review. Panel only.",
            "id revision project delivery host thread_ref",
            "id revision project delivery host thread_ref",
        );
    }
    if !ro {
        add(
            "create",
            "Open a card. human is the short outcome, info is context, plan is a list of steps. For a human decision provide question, options (recommended first) and recommendation (reason). threads contains thread IDs or URLs. Capture ideas with phase=idea or icebox. Epic requires kill_test. parent and depends_on are project-local UUIDs. Checklists use exact strings. before/after describe visible impact, operator_checks are manual. points estimate effort, budget_tok is advisory.",
            &format!("project title human agent acceptance threads info plan question options recommendation {}",deck::META),
            "project title",
        );
        add(
            "edit",
            "Patch an open card. Arrays replace previous values.",
            &format!("id revision title human agent acceptance threads info plan question options recommendation {}",deck::META),
            "id revision",
        );
        add("code","Dispatch your claimed low-risk card to the isolated code runner. Set files to exact allowed paths on creation. Produces a tested patch, never pushes.","id revision","id revision");
        add("note","Append a discussion entry, source or failed approach without losing the lease. Include reason with approach.","id revision text source approach reason","id revision text");
        add(
            "progress",
            "Update completed checklist strings and cumulative token spend during the lease.",
            "id revision completed tokens_used",
            "id revision",
        );
        add("reopen","Reopen a verified result with a reason. Downstream work becomes stale and needs replanning.","id revision reason","id revision reason");
        if may_decide {
            add("decide", "Record a human decision on the current question. Supply exactly one offered choice or a free reply.", "id revision choice reply","id revision");
        }
        add(
            "claim",
            "Acquire an open or expired card for 30 minutes. Owner may renew.",
            "id revision",
            "id revision",
        );
        add(
            "submit",
            "Submit proof text under the current lease (max 32768 bytes).",
            "id revision evidence completed tokens_used",
            "id revision evidence",
        );
        add(
            "verify",
            "Independent review. Fail reopens the card. Include review evidence in verdict.",
            "id revision pass verdict",
            "id revision pass verdict",
        );
    }
    out
}
fn permitted(user: &Identity) -> Vec<V> {
    let mut list = tools(user.read_only && !user.review_only, user.may_decide);
    if user.review_only {
        list.retain(|t| t["name"] == "cassette_verify");
    }
    list
}
async fn rpc(State(app): State<App>, headers: HeaderMap, Json(req): Json<V>) -> Response {
    if headers.contains_key("origin") {
        return StatusCode::FORBIDDEN.into_response();
    }
    let Some(user) = headers
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|h| h.strip_prefix("Bearer "))
        .and_then(|t| app.users.iter().find(|u| u.token == t))
    else {
        return StatusCode::UNAUTHORIZED.into_response();
    };
    // A trusted desktop adapter may provision only its own namespace.
    // Fixed credentials never accept an override of the server-side ACL.
    let scoped;
    let user = if user.auto_scope {
        let Some(key) = headers
            .get("x-workspace-id")
            .and_then(|v| v.to_str().ok())
            .filter(|s| {
                !s.is_empty()
                    && s.len() <= 64
                    && s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
            })
        else {
            return StatusCode::FORBIDDEN.into_response();
        };
        let project = format!("auto-{}-{key}", user.actor);
        scoped = Identity {
            actor: project.clone(),
            projects: vec![project],
            read_only: false,
            may_decide: false,
            auto_scope: false,
            review_only: false,
            token: String::new(),
        };
        &scoped
    } else {
        user
    };
    let id = &req["id"];
    let error = |code: i32, message: &str| {
        Json(json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}}))
            .into_response()
    };
    if req["jsonrpc"] != "2.0" || !req["method"].is_string() {
        return error(-32600, "Invalid request");
    }
    if req.get("id").is_none() {
        return StatusCode::ACCEPTED.into_response();
    }
    let p = &req["params"];
    let result = match req["method"].as_str().unwrap() {
        "initialize" => {
            let v = p["protocolVersion"]
                .as_str()
                .filter(|v| matches!(*v, "2025-03-26" | "2025-06-18" | "2025-11-25"))
                .unwrap_or("2025-11-25");
            json!({"protocolVersion":v,"capabilities":{"tools":{}},"serverInfo":{"name":"frello-server","version":env!("CARGO_PKG_VERSION")}})
        }
        "ping" => json!({}),
        "tools/list" => json!({"tools":permitted(user)}),
        "tools/call" => {
            let Some(tool) = permitted(user).into_iter().find(|t| t["name"] == p["name"]) else {
                return error(-32602, "Unknown or forbidden tool");
            };
            let empty = json!({});
            let args = p.get("arguments").unwrap_or(&empty);
            if !valid(&tool["inputSchema"], args) {
                return error(-32602, "Invalid arguments");
            }
            let mut args = args.clone();
            if let Some(source) = p["_meta"].get("fleet") {
                if !matches!(
                    p["name"].as_str(),
                    Some("cassette_code" | "cassette_submit")
                ) {
                    return error(-32602, "Unexpected source input");
                }
                args["_fleet"] = source.clone();
            }
            match execute(&app.db, user, p["name"].as_str().unwrap(), &args).await {
                Ok(value) => {
                    json!({"content":[{"type":"text","text":value.to_string()}],"structuredContent":value})
                }
                Err(msg) => json!({"isError":true,"content":[{"type":"text","text":msg}]}),
            }
        }
        _ => return error(-32601, "Method not found"),
    };
    Json(json!({"jsonrpc":"2.0","id":id,"result":result})).into_response()
}
fn valid(schema: &V, a: &V) -> bool {
    let Some(obj) = a.as_object() else {
        return false;
    };
    schema["required"]
        .as_array()
        .unwrap()
        .iter()
        .all(|k| obj.contains_key(k.as_str().unwrap()))
        && obj.iter().all(|(k, v)| {
            let prop = &schema["properties"][k];
            if prop["enum"]
                .as_array()
                .is_some_and(|values| !values.contains(v))
            {
                return false;
            }
            match prop["type"].as_str() {
                Some("string") => v.as_str().is_some_and(|s| {
                    !s.contains('\0')
                        && s.len()
                            <= match k.as_str() {
                                "id" | "after" | "project" => 128,
                                "title" => 512,
                                "evidence" => 32768,
                                _ => 4096,
                            }
                        && (!matches!(
                            k.as_str(),
                            "project"
                                | "title"
                                | "evidence"
                                | "verdict"
                                | "reason"
                                | "text"
                                | "approach"
                        ) || !s.trim().is_empty())
                }),
                Some("array") => v.as_array().is_some_and(|arr| {
                    arr.len() <= 32
                        && arr.iter().all(|s| {
                            s.as_str()
                                .is_some_and(|x| x.len() <= 512 && !x.contains('\0'))
                        })
                }),
                Some("integer") => v.as_i64().is_some_and(|n| {
                    n > 0 && n <= prop["maximum"].as_i64().unwrap_or(i64::MAX - 1)
                }),
                Some("boolean") => v.is_boolean(),
                _ => false,
            }
        })
}

const DB: &str = "Database unavailable";
async fn execute(pool: &Pool, u: &Identity, name: &str, a: &V) -> Result<V, &'static str> {
    if name == "cassette_reserve_delivery" {
        return delivery::reserve(pool, u, a).await;
    }
    let mut client = pool.get().await.map_err(|_| DB)?;
    let scope = &u.projects;
    let project = a["project"].as_str();
    if project.is_some_and(|p| !u.allows(p) || p == "*") {
        return Err("Project unavailable");
    }
    if name == "cassette_list" {
        let after = a["after"].as_str().unwrap_or("");
        let n = a["limit"].as_i64().unwrap_or(50).min(100);
        let mut items:Vec<V>=client.query("SELECT data - 'evidence' FROM deck WHERE ('*'=ANY($1::text[]) OR project=ANY($1)) AND ($2::text IS NULL OR project=$2) AND id>$3 AND (NOT $5::boolean OR (data->>'available')::boolean) ORDER BY id LIMIT $4",&[scope,&project,&after,&(n+1),&a["ready_only"].as_bool().unwrap_or(false)]).await.map_err(|_|DB)?.iter().map(|r|r.get(0)).collect();
        let mut next = V::Null;
        if items.len() > n as usize {
            items.pop();
            next = items.last().unwrap()["id"].clone()
        }
        return Ok(json!({"items":items,"next":next}));
    }
    let internal =
        u.token.is_empty() && matches!(u.actor.as_str(), "frello-rework" | "frello-code");
    let mut id = a["id"].as_str().unwrap_or("").to_owned();
    let tx = client.transaction().await.map_err(|_| DB)?;
    if name != "cassette_get" {
        if (u.read_only && !u.review_only) || (u.review_only && name != "cassette_verify") {
            return Err("Forbidden");
        }
        let key: String = if name == "cassette_create" {
            project.ok_or("Project required")?.to_owned()
        } else {
            tx.query_opt("SELECT project FROM cassettes WHERE id=$1 AND ('*'=ANY($2::text[]) OR project=ANY($2))",&[&id,scope]).await.map_err(|_|DB)?.ok_or("Card unavailable")?.get(0)
        };
        tx.query_one(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            &[&key],
        )
        .await
        .map_err(|_| DB)?;
        let mut card;
        let mut lease = "clear";
        if name == "cassette_create" {
            id = Uuid::new_v4().to_string();
            card = json!({"kind":"task","phase":"ready","revision":1,"state":"open","human":"","agent":"","acceptance":"","threads":[],"actor":null,"verifier":null,"verdict":null,"evidence":null,"sha256":null});
            tx.execute(
                "INSERT INTO cassettes(id,project,card) VALUES($1,$2,$3)",
                &[&id, &project, &card],
            )
            .await
            .map_err(|_| DB)?;
        } else {
            let row=tx.query_opt("SELECT card,coalesce(lease_until>clock_timestamp(),false) FROM cassettes WHERE id=$1 AND ('*'=ANY($2::text[]) OR project=ANY($2)) FOR UPDATE",&[&id,scope]).await.map_err(|_|DB)?.ok_or("Card unavailable")?;
            card = row.get(0);
            let active: bool = row.get(1);
            if card["revision"] != a["revision"] {
                return Err("Stale revision");
            }
            card["revision"] = json!(a["revision"].as_i64().unwrap() + 1);
            let owner = card["actor"] == u.actor;
            if matches!(
                name,
                "cassette_claim" | "cassette_submit" | "cassette_verify" | "cassette_code"
            ) && a["pass"] != false
            {
                let blocked: bool = tx
                    .query_one(
                        "SELECT jsonb_array_length(data->'blocked_by')>0 FROM deck WHERE id=$1",
                        &[&id],
                    )
                    .await
                    .map_err(|_| DB)?
                    .get(0);
                if blocked || card["phase"].as_str().is_some_and(|p| p != "ready") {
                    return Err("Replan or finish prerequisites before execution");
                }
            }
            if card["pending"] == true
                && !matches!(name, "cassette_decide" | "cassette_edit" | "cassette_note")
            {
                return Err("Waiting for a human decision");
            }
            if let Some(s) = a.get("_fleet") {
                if !owner
                    || !active
                    || card["state"] != "claimed"
                    || (name == "cassette_submit" && !coder::requested(&card))
                {
                    return Err("Snapshot requires leased code dispatch");
                }
                fleet::attach(&key, &mut card, s)?;
                tx.execute("UPDATE cassettes SET code_source=$2 WHERE id=$1", &[&id, s])
                    .await
                    .map_err(|_| DB)?;
            }
            match name {
                "cassette_note" => {
                    if internal {
                        if card["state"] != "open" || card["rework_pending"] != true {
                            return Err("Rework cancelled");
                        }
                        card["rework_pending"] = json!(false);
                        card["retry_requested"] = json!(true);
                    }
                    if a.get("approach").is_some() && a.get("reason").is_none() {
                        return Err("Explain the dead end");
                    }
                    if a.get("approach").is_some() {
                        let mut dead = card["dead_paths"].as_array().cloned().unwrap_or_default();
                        dead.push(json!({"approach":a["approach"],"reason":a["reason"],"source":a["source"]}));
                        card["dead_paths"] =
                            json!(dead.into_iter().rev().take(8).rev().collect::<Vec<_>>());
                    }
                    card["note_count"] = json!(card["note_count"].as_i64().unwrap_or(0) + 1);
                    lease = "keep";
                }
                "cassette_progress" if card["state"] == "claimed" && active && owner => {
                    deck::progress(&mut card, a, false)?;
                    lease = "keep";
                }
                "cassette_reopen" if card["state"] == "verified" => {
                    deck::reset(&mut card);
                    deck::invalidate(&tx, &key, &id, &u.actor).await?;
                }
                "cassette_decide"
                    if u.may_decide && card["state"] == "open" && card["pending"] == true =>
                {
                    let answer = match (a["choice"].as_str(), a["reply"].as_str()) {
                        (Some(v), None)
                            if card["options"]
                                .as_array()
                                .is_some_and(|xs| xs.contains(&a["choice"])) =>
                        {
                            v
                        }
                        (None, Some(v)) if !v.trim().is_empty() => v,
                        _ => return Err("Expected one current option or a nonempty reply"),
                    };
                    if card["review_escalation"] == true {
                        card["review_escalation"] = json!(false);
                        card["phase"] = json!(if answer == "Вернуть исполнителю" {
                            "ready"
                        } else {
                            "icebox"
                        });
                        card["consecutive_failures"] = json!(0);
                        card["retry_requested"] = json!(answer == "Вернуть исполнителю");
                    }
                    card["pending"] = json!(false);
                    card["decision"] = json!({"answer":answer,"question":card["question"],"actor":u.actor,"revision":card["revision"]});
                }
                "cassette_edit"
                    if card["state"] == "open"
                        && card["review_escalation"] != true
                        && a.as_object().unwrap().len() > 2 => {}
                "cassette_code" if card["state"] == "claimed" && active && owner => {
                    coder::authorize(&key, &card)?;
                    card["code_job"] = json!(true);
                    card["rework_pending"] = json!(true);
                    card["state"] = json!("open");
                    card["actor"] = V::Null;
                }
                "cassette_claim"
                    if card["state"] == "open"
                        || (card["state"] == "claimed" && (!active || owner)) =>
                {
                    card["rework_pending"] = json!(false);
                    card["retry_requested"] = json!(false);
                    card["code_job"] = json!(false);
                    card["actor"] = json!(u.actor);
                    card["state"] = json!("claimed");
                    lease = "start";
                }
                "cassette_submit"
                    if (card["state"] == "claimed" && active && owner)
                        || (internal
                            && card["state"] == "open"
                            && card["rework_pending"] == true) =>
                {
                    if internal {
                        card["actor"] = json!(u.actor);
                        card["rework_pending"] = json!(false);
                    }
                    if !internal && coder::requested(&card) {
                        coder::authorize(&key, &card)?;
                        card["code_job"] = json!(true);
                    }
                    deck::progress(&mut card, a, true)?;
                    card["evidence"] = a["evidence"].clone();
                    card["sha256"] = json!(format!(
                        "{:x}",
                        Sha256::digest(a["evidence"].as_str().unwrap().as_bytes())
                    ));
                    card["auto_review"] = json!(true);
                    card["state"] = json!("submitted");
                }
                "cassette_verify" if card["state"] == "submitted" && !owner => {
                    card["auto_review"] = json!(false);
                    if a["pass"] == true {
                        card["consecutive_failures"] = json!(0);
                        card["verifier"] = json!(u.actor);
                        card["verdict"] = a["verdict"].clone();
                        card["state"] = json!("verified");
                    } else {
                        deck::reset(&mut card);
                        card["fail_count"] = json!(card["fail_count"].as_i64().unwrap_or(0) + 1);
                        deck::reject(&mut card, &a["verdict"], u.review_only);
                    }
                }
                _ => return Err("Invalid state, lease or actor"),
            }
        }
        if card["retry_requested"] == true
            && matches!(name, "cassette_verify" | "cassette_decide")
            && rework::enabled()
        {
            card["retry_requested"] = json!(false);
            card["rework_pending"] = json!(true);
        }
        let release_source = matches!(name, "cassette_edit" | "cassette_claim" | "cassette_reopen")
            || card["state"] == "verified"
            || (internal && name == "cassette_note")
            || (name == "cassette_decide" && card["phase"] == "icebox");
        if release_source && card.get("fleet_repo").is_some() {
            tx.execute("UPDATE cassettes SET code_source=NULL WHERE id=$1", &[&id])
                .await
                .map_err(|_| DB)?;
            if card["state"] != "verified" {
                fleet::clear(&mut card);
            }
        }
        if name == "cassette_edit" {
            card["code_job"] = json!(false);
            card["rework_pending"] = json!(false);
        }
        if name == "cassette_create" || name == "cassette_edit" {
            deck::patch(&mut card, a)?;
            if a.get("question").is_some() {
                let opts = a["options"]
                    .as_array()
                    .ok_or("Include options with question")?;
                if a["question"].as_str().unwrap_or("").trim().is_empty()
                    || opts.is_empty()
                    || opts.len() > 8
                    || opts
                        .iter()
                        .any(|o| o.as_str().unwrap_or("").trim().is_empty())
                    || opts.iter().collect::<std::collections::HashSet<_>>().len() != opts.len()
                {
                    return Err("Provide a question and 1-8 distinct options");
                }
                card["pending"] = json!(true);
                card["decision"] = V::Null;
                card["recommendation"] = json!("");
            } else if a.get("options").is_some() || a.get("recommendation").is_some() {
                return Err("Include question with options");
            } else if !card["decision"].is_null() {
                return Err("Ask a fresh question before changing an approved card");
            }
        }
        for k in [
            "title",
            "human",
            "agent",
            "acceptance",
            "threads",
            "question",
            "options",
            "info",
            "plan",
            "recommendation",
        ] {
            if let Some(v) = a.get(k) {
                card[k] = v.clone()
            }
        }
        tx.execute("UPDATE cassettes SET card=$2,review_after=NULL,updated_at=clock_timestamp(),lease_until=CASE WHEN $3='start' THEN clock_timestamp()+interval '30 minutes' WHEN $3='keep' THEN lease_until END WHERE id=$1",&[&id,&card,&lease]).await.map_err(|_|DB)?;
        if matches!(name, "cassette_create" | "cassette_edit") {
            deck::validate(&tx, &key, &id, &card).await?;
        }
        let event = json!({"action":name,"actor":u.actor,"revision":card["revision"],"arguments":fleet::event_args(a),"sha256":card["sha256"]});
        tx.execute(
            "INSERT INTO events(cassette,event) VALUES($1,$2)",
            &[&id, &event],
        )
        .await
        .map_err(|_| DB)?;
    }
    let value=tx.query_opt("SELECT data || jsonb_build_object('history',(SELECT jsonb_agg(event || jsonb_build_object('at',at) ORDER BY id) FROM events WHERE cassette=c.id)) FROM deck c WHERE id=$1 AND ('*'=ANY($2::text[]) OR project=ANY($2))",&[&id,scope]).await.map_err(|_|DB)?.ok_or("Card unavailable")?.get(0);
    tx.commit().await.map_err(|_| DB)?;
    Ok(value)
}
