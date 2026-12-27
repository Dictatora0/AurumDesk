"""v6. Keep event conditions and per-attempt contents after queue edits."""

DDL = (
    "ALTER TABLE alert_events ADD COLUMN condition TEXT",
    "ALTER TABLE rules ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE fund_rules ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
    # A purchase changes plans.version too. Only invalidate other batches if
    # monitoring itself changed, including a pause/resume during handoff.
    "ALTER TABLE plans ADD COLUMN monitor_version INTEGER NOT NULL DEFAULT 1",
    """CREATE TRIGGER pause_revision AFTER UPDATE OF paused ON plans
       WHEN NEW.paused != OLD.paused BEGIN
       UPDATE plans SET monitor_version=monitor_version+1 WHERE id=NEW.id;
       END""",
    """CREATE TRIGGER fund_revision AFTER UPDATE OF enabled ON fund_rules
       WHEN NEW.enabled != OLD.enabled BEGIN
       UPDATE fund_rules SET version=version+1 WHERE id=NEW.id;
       END""",
    """CREATE TRIGGER feed_revision AFTER UPDATE OF enabled ON fund_feeds
       WHEN NEW.enabled != OLD.enabled BEGIN
       UPDATE fund_rules SET version=version+1 WHERE asset=NEW.asset;
       UPDATE plans SET monitor_version=monitor_version+1 WHERE asset=NEW.asset;
       END""",
    # Fund and analysis workers insert events directly, outside events.evaluate.
    """CREATE TRIGGER fund_condition AFTER INSERT ON alert_events
       WHEN NEW.rule LIKE 'fund:%' BEGIN
       UPDATE alert_events SET condition=(SELECT json_object(
           'asset',asset,'version',version,'mode',direction,'threshold',threshold)
           FROM fund_rules WHERE id=substr(NEW.rule,6)) WHERE id=NEW.id;
       END""",
    """CREATE TRIGGER signal_condition AFTER INSERT ON alert_events
       WHEN NEW.rule LIKE 'signal:%' BEGIN
       UPDATE alert_events SET condition=json_object('asset','gold','version',
           CAST(substr(NEW.rule,8) AS INTEGER),'mode','signal') WHERE id=NEW.id;
       END""",
    """CREATE TABLE notification_filters(
        event_id INTEGER NOT NULL REFERENCES alert_events,
        batch_id INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL,
        PRIMARY KEY(event_id,batch_id))""",
    """CREATE TABLE notification_attempts(
        notification INTEGER NOT NULL REFERENCES outbox,
        attempt INTEGER NOT NULL, at INTEGER NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, items TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'sending',
        resolved INTEGER, detail TEXT, PRIMARY KEY(notification,attempt))""",
    # A cutover, TTL, or fund disable may expire a whole job outside the
    # per-item renderer. Existing, more specific removal reasons take priority.
    """CREATE TRIGGER notification_expiry AFTER UPDATE OF status ON outbox
       WHEN NEW.status='expired' AND OLD.status='pending' BEGIN
       INSERT OR IGNORE INTO notification_filters(event_id,batch_id,reason)
       SELECT e.id,coalesce(h.batch_id,0),coalesce(NEW.detail,'已过期')
       FROM alert_events e LEFT JOIN plan_hits h ON h.event_id=e.id
       WHERE e.notification=NEW.id;
       END""",
    # Keep only comparisons that could straddle a not-yet-reported wake.
    """CREATE TABLE conversion_checkpoints(
       rule TEXT NOT NULL, quote_id INTEGER NOT NULL REFERENCES quotes,
       oldest INTEGER NOT NULL, latest INTEGER NOT NULL, previous_level INTEGER NOT NULL,
       previous_quote INTEGER REFERENCES quotes,
       replay_after_id INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(rule,quote_id))""",
    "CREATE INDEX outbox_status ON outbox(status,id)",
    "CREATE INDEX unresolved_handoff ON notification_attempts(at) WHERE status='sending'",
)
