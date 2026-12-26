//! Only a trusted desktop may consume a send permit. A lost acknowledgement
//! cannot be retried safely, so even the winning host never receives it twice.
use super::{json, Identity, Pool, Uuid, DB, V};

fn eligible(card: &V, req: &V) -> bool {
    card["revision"] == req["revision"]
        && card["phase"] == "ready"
        && card["pending"] != true
        && card["blocked_by"] == json!([])
        && card["threads"]
            .as_array()
            .is_some_and(|ts| ts.contains(&req["thread_ref"]))
        && match req["delivery"].as_str() {
            Some("patch") => {
                card["state"] == "verified"
                    && card["risk"] == "low"
                    && card["actor"] == "frello-code"
                    && card["verifier"] == "frello-review"
                    && card["test_profile"].is_string()
            }
            Some("retry") => {
                card["state"] == "open"
                    && card["available"] == true
                    && card["retry_requested"] == true
            }
            _ => false,
        }
}

pub async fn reserve(pool: &Pool, user: &Identity, req: &V) -> Result<V, &'static str> {
    if !user.may_decide || user.read_only || user.review_only {
        return Err("Forbidden");
    }
    let host = req["host"]
        .as_str()
        .filter(|v| matches!(*v, "laptop" | "imac"))
        .ok_or("Unknown host")?;
    let id = req["id"].as_str().ok_or("Missing card")?;
    let target = req["thread_ref"]
        .as_str()
        .filter(|v| !v.is_empty())
        .ok_or("Missing thread")?;
    let mut conn = pool.get().await.map_err(|_| DB)?;
    let tx = conn.transaction().await.map_err(|_| DB)?;
    let row=tx.query_opt("SELECT project FROM cassettes WHERE id=$1 AND ('*'=ANY($2::text[]) OR project=ANY($2)) FOR UPDATE",
        &[&id,&user.projects]).await.map_err(|_|DB)?.ok_or("Card unavailable")?;
    if req["project"] != row.get::<_, String>(0) {
        return Err("Project mismatch");
    }
    let card: V = tx
        .query_one("SELECT data FROM deck WHERE id=$1", &[&id])
        .await
        .map_err(|_| DB)?
        .get(0);
    if !eligible(&card, req) {
        return Err("Stale or ineligible delivery");
    }
    let review:i64=tx.query_opt("SELECT id FROM events WHERE cassette=$1 AND event->>'action'='cassette_verify' ORDER BY id DESC LIMIT 1",
        &[&id]).await.map_err(|_|DB)?.ok_or("No review")?.get(0);
    let nonce = Uuid::new_v4().to_string();
    let granted=tx.execute("INSERT INTO delivery_reservations(review_id,reservation,host,thread_ref) VALUES($1,$2,$3,$4) ON CONFLICT(review_id) DO NOTHING",
        &[&review,&nonce,&host,&target]).await.map_err(|_|DB)?==1;
    let row=tx.query_one("SELECT reservation,host,reserved_at::text FROM delivery_reservations WHERE review_id=$1",
        &[&review]).await.map_err(|_|DB)?;
    tx.commit().await.map_err(|_| DB)?;
    Ok(
        json!({"granted":granted,"review":review,"reservation":row.get::<_,String>(0),
        "winner":row.get::<_,String>(1),"reserved_at":row.get::<_,String>(2)}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_current_bound_delivery() {
        let mut card = json!({"revision":5,"phase":"ready","threads":["thread"],"blocked_by":[],
            "state":"verified","risk":"low","actor":"frello-code","verifier":"frello-review","test_profile":"python"});
        let mut req = json!({"revision":5,"delivery":"patch","thread_ref":"thread"});
        assert!(eligible(&card, &req));
        for (field, val) in [
            ("revision", json!(6)),
            ("pending", json!(true)),
            ("blocked_by", json!(["dep"])),
            ("threads", json!(["other"])),
            ("actor", json!("other")),
            ("state", json!("open")),
        ] {
            let mut other = card.clone();
            other[field] = val;
            assert!(!eligible(&other, &req));
        }
        req["delivery"] = json!("retry");
        assert!(!eligible(&card, &req));
        card["state"] = json!("open");
        card["available"] = json!(true);
        card["retry_requested"] = json!(true);
        assert!(eligible(&card, &req));
        card["retry_requested"] = json!(false);
        assert!(!eligible(&card, &req));
    }
}
