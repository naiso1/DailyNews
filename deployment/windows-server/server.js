"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");
const crypto = require("crypto");
const { gzip } = require("zlib");
const { promisify } = require("util");
const { DatabaseSync } = require("node:sqlite");

const EDITION = process.env.DAILYNEWS_EDITION || "interior";
if (!["interior", "exterior"].includes(EDITION)) throw new Error("Unknown DAILYNEWS_EDITION");
const IS_EXTERIOR = EDITION === "exterior";
const BASE_PATH = IS_EXTERIOR ? "/exterior" : "";
const sharedConfigFile = path.join(__dirname, "shared-identity.json");
const sharedConfig = fs.existsSync(sharedConfigFile) ? JSON.parse(fs.readFileSync(sharedConfigFile, "utf8").replace(/^\uFEFF/, "")) : {};
const IDENTITY_DB_FILE = process.env.DAILYNEWS_IDENTITY_DB || sharedConfig.identityDb;
const EXTERIOR_DB_FILE = process.env.DAILYNEWS_EXTERIOR_DB || sharedConfig.exteriorDb;
const SHARED_IDENTITY = Boolean(IDENTITY_DB_FILE);
if (Boolean(EXTERIOR_DB_FILE) !== SHARED_IDENTITY) throw new Error("Both shared identity database paths are required.");
const REMOVAL_REASONS = Object.freeze([
  { key: "out_of_scope", label: "対象外" }, { key: "duplicate", label: "重複" },
  { key: "summary_error", label: "誤要約" }, { key: "image_mismatch", label: "画像不一致" },
  { key: "broken_link", label: "リンク不良" }, { key: "other", label: "その他" },
]);
const FEEDBACK_STATUSES = new Set(["new", "in_review", "resolved", "dismissed"]);
const FEEDBACK_CATEGORIES = new Set(["improvement", "bug", "article", "idea", "other"]);
const POLICY_PRESETS = Object.freeze([
  { key: "exclude_non_passenger_vehicles", label: "乗用車以外を除外", description: "二輪車など乗用車向け開発の対象外となる記事を除外します。" },
  { key: "exclude_off_topic", label: "自動車開発と無関係な記事を除外", description: "旅行・宇宙・ローン案内など、対象分野への具体的な関連がない記事を除外します。" },
  ...(!IS_EXTERIOR ? [
    { key: "seat_requires_transferable_value", label: "シート記事は応用できる知見を重視", description: "シート単体の商品紹介より、材料・構造・機能など他の内装にも応用できる情報を選びます。" },
    { key: "interior_lighting_only", label: "照明記事は内装に関連するものを選定", description: "車室内の照明・表示・加飾に関係する情報を優先します。" },
    { key: "require_development_value", label: "開発に役立つ具体情報を重視", description: "材料・構造・技術・使い方など、開発の検討に使える具体的な情報を選びます。" },
  ] : []),
]);
// An exterior process must never open the legacy interior database by default.
const ROOT = path.resolve(process.env.DAILYNEWS_ROOT || path.join(__dirname, "..", ...(IS_EXTERIOR ? ["exterior"] : [])));
const RELEASES_DIR = path.join(ROOT, "releases");
const ACTIVE_RELEASE_FILE = path.join(ROOT, "active-release.txt");
const DATA_DIR = path.join(ROOT, "data");
// An explicitly enabled, private deployment policy; absent/invalid means HTTPS only.
const copilotConnectionPolicyFile = path.join(IDENTITY_DB_FILE ? path.dirname(IDENTITY_DB_FILE) : DATA_DIR, 'copilot-connection.json');
let copilotIntranetHttpSignIn = false;
try {
  copilotIntranetHttpSignIn = JSON.parse(fs.readFileSync(copilotConnectionPolicyFile, 'utf8').replace(/^\uFEFF/, '')).allowIntranetHttpSignIn === true;
} catch (_) { /* Keep the HTTPS-only default. */ }
const COPILOT_HTTP_CLIENTS = ['127.0.0.1', '::1', '202.15.67.0/24', '172.29.0.0/16'];
const PUBLIC_CONFIG = Object.freeze({
  id: EDITION,
  name: IS_EXTERIOR ? "外装製品デイリーニュース" : "内装製品デイリーニュース",
  basePath: BASE_PATH,
  apiBase: `${BASE_PATH}/api`,
  allowGuestRead: IS_EXTERIOR,
  imageGenerationEnabled: !IS_EXTERIOR,
  sharedIdentity: SHARED_IDENTITY,
  copilotQuestions: true,
  copilotIntranetHttpSignIn,
});
const DB_FILE = path.join(DATA_DIR, "dailynews.sqlite");
const LOG_FILE = path.join(ROOT, "logs", "server.log");
const HOST = process.env.DAILYNEWS_HOST || "202.15.67.132";
const PORT = Number(process.env.DAILYNEWS_PORT || 8082);
const ALLOWED_CLIENTS = (
  process.env.DAILYNEWS_ALLOWED_CLIENTS ||
  "127.0.0.1,::1,202.15.67.0/24,172.29.0.0/16"
)
  .split(",")
  .map((value) => value.trim())
  .filter(Boolean);
const TRUSTED_PROXIES = ["127.0.0.1", "::1", "202.15.67.132"];
const SESSION_COOKIE = !SHARED_IDENTITY && IS_EXTERIOR ? "dailynews_exterior_session" : "dailynews_session";
const SESSION_MAX_AGE_SECONDS = 180 * 24 * 60 * 60;
const AUTH_ATTEMPT_WINDOW_MS = 10 * 60 * 1000;
const AUTH_ATTEMPT_LIMIT = 12;
const authAttempts = new Map();
// Private, persistent configuration: never packaged with the public release.
const adminEmailsFile = path.join(DATA_DIR, "admin-emails.json");
const configuredAdminEmails = fs.existsSync(adminEmailsFile)
  ? JSON.parse(fs.readFileSync(adminEmailsFile, "utf8").replace(/^\uFEFF/, "")) : [];
if (!Array.isArray(configuredAdminEmails) || configuredAdminEmails.some((email) =>
  typeof email !== "string" || email.length > 254 || !/^[^\s@*]+@[^\s@*]+\.[^\s@*]+$/.test(email.trim()))) {
  throw new Error("admin-emails.json must contain an array of exact email addresses.");
}
const ADMIN_EMAILS = new Set(
  [...(process.env.DAILYNEWS_ADMIN_EMAILS || "yuki.nakamura@toyoda-gosei.co.jp").split(","), ...configuredAdminEmails]
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean),
);

const MIME_TYPES = new Map([
  [".cer", "application/pkix-cert"],
  [".css", "text/css; charset=utf-8"],
  [".gif", "image/gif"],
  [".html", "text/html; charset=utf-8"],
  [".ico", "image/x-icon"],
  [".jpeg", "image/jpeg"],
  [".jpg", "image/jpeg"],
  [".js", "text/javascript; charset=utf-8"],
  [".json", "application/json; charset=utf-8"],
  [".png", "image/png"],
  [".ps1", "text/plain; charset=utf-8"],
  [".svg", "image/svg+xml"],
  [".webp", "image/webp"],
]);

fs.mkdirSync(DATA_DIR, { recursive: true });
const db = new DatabaseSync(DB_FILE);
db.exec(`
  PRAGMA journal_mode = WAL;
  PRAGMA synchronous = NORMAL;
  PRAGMA foreign_keys = ON;
  PRAGMA busy_timeout = 5000;

  CREATE TABLE IF NOT EXISTS interactions (
    item_id TEXT PRIMARY KEY,
    likes INTEGER NOT NULL DEFAULT 0 CHECK (likes >= 0),
    reads INTEGER NOT NULL DEFAULT 0 CHECK (reads >= 0),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  );

  CREATE TABLE IF NOT EXISTS client_likes (
    item_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (item_id, client_id),
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    user_name TEXT NOT NULL DEFAULT 'Guest',
    comment_text TEXT NOT NULL,
    client_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE
  );

  CREATE INDEX IF NOT EXISTS comments_item_id_idx
    ON comments(item_id, id);

  CREATE TABLE IF NOT EXISTS article_reads (
    item_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    date_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (item_id, client_id, date_key),
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS access_daily (
    date_key TEXT PRIMARY KEY,
    visit_count INTEGER NOT NULL DEFAULT 0 CHECK (visit_count >= 0)
  );

  CREATE TABLE IF NOT EXISTS access_clients (
    client_id TEXT NOT NULL,
    date_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (client_id, date_key)
  );

  CREATE TABLE IF NOT EXISTS settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL
  );

  INSERT OR IGNORE INTO settings(setting_key, setting_value)
    VALUES ('total_visits', '0');

  CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    email_verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  );

  CREATE TABLE IF NOT EXISTS mail_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT,
    user_id INTEGER UNIQUE,
    enabled INTEGER NOT NULL DEFAULT ${IS_EXTERIOR ? 0 : 1},
    source TEXT NOT NULL DEFAULT 'manual'
      CHECK (source IN ('manual', 'registered_user')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
  );

  CREATE INDEX IF NOT EXISTS mail_subscriptions_enabled_idx
    ON mail_subscriptions(enabled, email);

  CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE INDEX IF NOT EXISTS sessions_user_id_idx
    ON sessions(user_id, expires_at);

  CREATE TABLE IF NOT EXISTS user_usage_daily (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date_key TEXT NOT NULL,
    first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, date_key)
  );
  CREATE INDEX IF NOT EXISTS user_usage_daily_date_idx ON user_usage_daily(date_key);
  INSERT OR IGNORE INTO settings(setting_key, setting_value)
    VALUES ('edition_usage_started_at', CURRENT_TIMESTAMP);

  CREATE TABLE IF NOT EXISTS user_likes (
    item_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (item_id, user_id),
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS user_irrelevant (
    item_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (item_id, user_id),
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS hidden_items (
    item_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    created_by INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE,
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
  );

  CREATE TABLE IF NOT EXISTS item_image_overrides (
    item_id TEXT PRIMARY KEY,
    image_url TEXT NOT NULL,
    updated_by INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (item_id) REFERENCES interactions(item_id) ON DELETE CASCADE,
    FOREIGN KEY (updated_by) REFERENCES users(id) ON DELETE SET NULL
  );

  CREATE TABLE IF NOT EXISTS user_favorites (
    item_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (item_id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS comment_likes (
    comment_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (comment_id, user_id),
    FOREIGN KEY (comment_id) REFERENCES comments(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    message TEXT NOT NULL,
    item_id TEXT,
    page_url TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
  );

  CREATE INDEX IF NOT EXISTS feedback_user_id_idx
    ON feedback(user_id, id DESC);
`);

function ensureColumn(tableName, columnName, definition) {
  const columns = db.prepare(`PRAGMA table_info(${tableName})`).all();
  if (!columns.some((column) => column.name === columnName)) {
    db.exec(`ALTER TABLE ${tableName} ADD COLUMN ${columnName} ${definition}`);
  }
}

ensureColumn("comments", "user_id", "INTEGER REFERENCES users(id)");
ensureColumn("comments", "parent_comment_id", "INTEGER REFERENCES comments(id)");
ensureColumn("users", "is_admin", "INTEGER NOT NULL DEFAULT 0");
ensureColumn("item_image_overrides", "image_urls", "TEXT");
db.exec(`
  CREATE TABLE IF NOT EXISTS user_article_reads (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_id TEXT NOT NULL, date_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(user_id, item_id, date_key)
  );
  INSERT OR IGNORE INTO settings(setting_key, setting_value)
    VALUES ('group_reads_started_at', CURRENT_TIMESTAMP);
`);
const recordUserArticleRead = db.prepare("INSERT OR IGNORE INTO user_article_reads(user_id,item_id,date_key) VALUES (?,?,?)");
function overrideImages(row) {
  if (!row) return [];
  try { const urls = JSON.parse(row.image_urls); if (Array.isArray(urls) && urls.length) return urls; } catch (_) {}
  return row.image_url ? [row.image_url] : [];
}
ensureColumn("hidden_items", "reason_code", "TEXT NOT NULL DEFAULT 'other'");
ensureColumn("hidden_items", "item_kind", "TEXT NOT NULL DEFAULT 'news'");
ensureColumn("hidden_items", "edition", `TEXT NOT NULL DEFAULT '${EDITION}'`);
ensureColumn("hidden_items", "source_url", "TEXT NOT NULL DEFAULT ''");
ensureColumn("feedback", "item_kind", "TEXT");
ensureColumn("feedback", "edition", `TEXT NOT NULL DEFAULT '${EDITION}'`);
ensureColumn("feedback", "admin_note", "TEXT NOT NULL DEFAULT ''");
ensureColumn("feedback", "updated_at", "TEXT");
ensureColumn("feedback", "updated_by", "INTEGER");

db.exec(`
  CREATE TABLE IF NOT EXISTS moderation_migrations (name TEXT PRIMARY KEY, completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
  CREATE TABLE IF NOT EXISTS moderation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, edition TEXT NOT NULL, item_id TEXT NOT NULL,
    item_kind TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('hide','reason_changed','restore','legacy_snapshot')),
    reason_code TEXT NOT NULL, reason TEXT NOT NULL, source_url TEXT NOT NULL DEFAULT '', actor_user_id INTEGER,
    event_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    legacy_created_at TEXT, legacy_updated_at TEXT
  );
  CREATE INDEX IF NOT EXISTS moderation_events_time_idx ON moderation_events(event_at, id);
  CREATE INDEX IF NOT EXISTS moderation_events_item_idx ON moderation_events(item_id, id);
  CREATE TABLE IF NOT EXISTS feedback_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, feedback_id INTEGER NOT NULL, status TEXT NOT NULL,
    admin_note TEXT NOT NULL DEFAULT '', actor_user_id INTEGER, source TEXT NOT NULL,
    event_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  );
  CREATE INDEX IF NOT EXISTS feedback_events_item_idx ON feedback_events(feedback_id, id);
  CREATE TABLE IF NOT EXISTS selection_policy_approvals (
    policy_key TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
    review_status TEXT NOT NULL DEFAULT 'pending' CHECK(review_status IN ('approved','pending')),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, version INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL, approved_by INTEGER, admin_note TEXT NOT NULL DEFAULT ''
  );
  CREATE TABLE IF NOT EXISTS selection_policy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, edition TEXT NOT NULL, policy_key TEXT NOT NULL,
    enabled INTEGER NOT NULL, review_status TEXT NOT NULL, admin_note TEXT NOT NULL DEFAULT '',
    actor_user_id INTEGER, source TEXT NOT NULL, version INTEGER NOT NULL,
    event_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
  );
`);

function classifyLegacyRemoval(reason) {
  const text = String(reason || "");
  if (/重複|同じ記事|二重掲載/.test(text)) return "duplicate";
  if (/画像|写真/.test(text) && /違|誤|一致|関係/.test(text)) return "image_mismatch";
  if (/URL|リンク/i.test(text) && /違|誤|切れ|開け|不良/.test(text)) return "broken_link";
  if (/誤訳|誤要約|要約.*(?:違|誤)|内容.*誤/.test(text)) return "summary_error";
  if (/対象外|関連(?:が)?(?:無|な)|関係(?:が)?(?:無|な)|バイクの記事|バイクは商権外|商圏でなく|(?:シート|内装).*(?:不要|いらない|参考に(?:も)?ならない)/.test(text)) return "out_of_scope";
  return "other";
}

// Import only the state actually present at migration time. This is a snapshot,
// not invented hide/restore events. Restarts never recreate removed history.
withTransaction(() => {
  if (!db.prepare("SELECT 1 FROM moderation_migrations WHERE name = ?").get("hidden_snapshot_v1")) {
    for (const row of db.prepare("SELECT * FROM hidden_items").all()) {
      const reasonCode = classifyLegacyRemoval(row.reason);
      const kind = /^(?:idea-)?\d+$/.test(row.item_id) ? "idea" : "news";
      db.prepare("UPDATE hidden_items SET reason_code=?,item_kind=?,edition=? WHERE item_id=?")
        .run(reasonCode, kind, EDITION, row.item_id);
      db.prepare(`INSERT INTO moderation_events(edition,item_id,item_kind,action,reason_code,reason,source_url,
        actor_user_id,event_at,legacy_created_at,legacy_updated_at) VALUES(?,?,?,'legacy_snapshot',?,?,?,?,?,?,?)`)
        .run(EDITION, row.item_id, kind, reasonCode, row.reason, row.source_url || "", row.created_by,
          row.updated_at || row.created_at, row.created_at, row.updated_at);
    }
    db.prepare("INSERT INTO moderation_migrations(name) VALUES (?)").run("hidden_snapshot_v1");
  }
  for (const preset of POLICY_PRESETS) {
    if (db.prepare("SELECT 1 FROM selection_policy_approvals WHERE policy_key=?").get(preset.key)) continue;
    const enabled = IS_EXTERIOR ? 0 : 1;
    const review = IS_EXTERIOR ? "pending" : "approved";
    const source = IS_EXTERIOR ? "default_pending" : "initial_user_request";
    const note = IS_EXTERIOR ? "外装版では管理者による確認後に有効化します。" : "改善方針をすべて対応するという利用者の依頼に基づく初期設定。個別管理者の操作ではありません。";
    db.prepare(`INSERT INTO selection_policy_approvals(policy_key,enabled,review_status,source,approved_by,admin_note)
      VALUES(?,?,?,?,NULL,?)`).run(preset.key, enabled, review, source, note);
    db.prepare(`INSERT INTO selection_policy_events(edition,policy_key,enabled,review_status,admin_note,actor_user_id,source,version)
      VALUES(?,?,?,?,?,NULL,?,1)`).run(EDITION, preset.key, enabled, review, note, source);
  }
});
db.exec(`
  CREATE INDEX IF NOT EXISTS comments_user_id_idx
    ON comments(user_id, id DESC);
  CREATE INDEX IF NOT EXISTS comments_parent_id_idx
    ON comments(parent_comment_id, id);

  CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    actor_user_id INTEGER,
    notification_type TEXT NOT NULL,
    item_id TEXT NOT NULL,
    comment_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (comment_id) REFERENCES comments(id) ON DELETE CASCADE
  );

  CREATE INDEX IF NOT EXISTS notifications_user_idx
    ON notifications(user_id, read_at, id DESC);
  CREATE INDEX IF NOT EXISTS notifications_comment_idx
    ON notifications(comment_id, notification_type, actor_user_id);
`);

const statements = {
  ensureInteraction: db.prepare(`
    INSERT OR IGNORE INTO interactions(item_id) VALUES (?)
  `),
  interaction: db.prepare(`
    SELECT
      i.item_id,
      i.likes,
      i.reads,
      COUNT(c.id) AS comments
    FROM interactions i
    LEFT JOIN comments c ON c.item_id = i.item_id
    WHERE i.item_id = ?
    GROUP BY i.item_id
  `),
  interactions: db.prepare(`
    SELECT
      i.item_id,
      i.likes,
      i.reads,
      COUNT(c.id) AS comments
    FROM interactions i
    LEFT JOIN comments c ON c.item_id = i.item_id
    GROUP BY i.item_id
  `),
  comments: db.prepare(`
    SELECT id, user_name, comment_text, client_id, user_id, parent_comment_id, created_at
    FROM comments
    WHERE item_id = ?
    ORDER BY id
  `),
  hasLike: db.prepare(`
    SELECT 1 AS found FROM client_likes WHERE item_id = ? AND client_id = ?
  `),
  insertLike: db.prepare(`
    INSERT OR IGNORE INTO client_likes(item_id, client_id) VALUES (?, ?)
  `),
  deleteLike: db.prepare(`
    DELETE FROM client_likes WHERE item_id = ? AND client_id = ?
  `),
  clientLikes: db.prepare(`
    SELECT item_id FROM client_likes WHERE client_id = ?
  `),
  hasUserLike: db.prepare(`
    SELECT 1 AS found FROM user_likes WHERE item_id = ? AND user_id = ?
  `),
  likeUsers: db.prepare(`
    SELECT u.display_name
    FROM user_likes l
    JOIN users u ON u.id = l.user_id
    WHERE l.item_id = ?
    ORDER BY l.created_at, u.id
  `),
  allLikeUsers: db.prepare(`
    SELECT l.item_id, u.display_name
    FROM user_likes l
    JOIN users u ON u.id = l.user_id
    ORDER BY l.item_id, l.created_at, u.id
  `),
  insertUserLike: db.prepare(`
    INSERT OR IGNORE INTO user_likes(item_id, user_id) VALUES (?, ?)
  `),
  deleteUserLike: db.prepare(`
    DELETE FROM user_likes WHERE item_id = ? AND user_id = ?
  `),
  hasUserIrrelevant: db.prepare(`
    SELECT 1 AS found FROM user_irrelevant WHERE item_id = ? AND user_id = ?
  `),
  insertUserIrrelevant: db.prepare(`
    INSERT OR IGNORE INTO user_irrelevant(item_id, user_id) VALUES (?, ?)
  `),
  deleteUserIrrelevant: db.prepare(`
    DELETE FROM user_irrelevant WHERE item_id = ? AND user_id = ?
  `),
  irrelevantCount: db.prepare(`
    SELECT COUNT(*) AS count FROM user_irrelevant WHERE item_id = ?
  `),
  allIrrelevantCounts: db.prepare(`
    SELECT item_id, COUNT(*) AS count FROM user_irrelevant GROUP BY item_id
  `),
  hiddenItem: db.prepare(`
    SELECT h.item_id, h.reason, h.reason_code, h.item_kind, h.edition, h.source_url, h.created_by, h.created_at, h.updated_at,
           COALESCE(u.display_name, '') AS created_by_name
    FROM hidden_items h
    LEFT JOIN users u ON u.id = h.created_by
    WHERE h.item_id = ?
  `),
  allHiddenItems: db.prepare(`
    SELECT h.item_id, h.reason, h.reason_code, h.item_kind, h.edition, h.source_url, h.created_by, h.created_at, h.updated_at,
           COALESCE(u.display_name, '') AS created_by_name
    FROM hidden_items h
    LEFT JOIN users u ON u.id = h.created_by
    ORDER BY h.updated_at DESC
  `),
  hideItem: db.prepare(`
    INSERT INTO hidden_items(item_id, reason, created_by, reason_code, item_kind, edition, source_url)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(item_id) DO UPDATE SET
      reason = excluded.reason,
      created_by = excluded.created_by,
      reason_code = excluded.reason_code,
      item_kind = excluded.item_kind,
      edition = excluded.edition,
      source_url = excluded.source_url,
      updated_at = CURRENT_TIMESTAMP
  `),
  restoreHiddenItem: db.prepare(`
    DELETE FROM hidden_items WHERE item_id = ?
  `),
  itemImageOverride: db.prepare(`
    SELECT item_id, image_url, image_urls, updated_by, created_at, updated_at
    FROM item_image_overrides WHERE item_id = ?
  `),
  allItemImageOverrides: db.prepare(`
    SELECT item_id, image_url, image_urls, updated_by, created_at, updated_at
    FROM item_image_overrides ORDER BY updated_at DESC
  `),
  upsertItemImageOverride: db.prepare(`
    INSERT INTO item_image_overrides(item_id, image_url, updated_by, image_urls)
    VALUES (?, ?, ?, ?)
    ON CONFLICT(item_id) DO UPDATE SET
      image_url = excluded.image_url,
      image_urls = excluded.image_urls,
      updated_by = excluded.updated_by,
      updated_at = CURRENT_TIMESTAMP
  `),
  deleteItemImageOverride: db.prepare(`
    DELETE FROM item_image_overrides WHERE item_id = ?
  `),
  changeLikes: db.prepare(`
    UPDATE interactions
    SET likes = MAX(0, likes + ?), updated_at = CURRENT_TIMESTAMP
    WHERE item_id = ?
  `),
  insertComment: db.prepare(`
    INSERT INTO comments(item_id, user_name, comment_text, client_id, user_id, parent_comment_id)
    VALUES (?, ?, ?, ?, ?, ?)
  `),
  findComment: db.prepare(`
    SELECT id, item_id, user_name, comment_text, client_id, user_id, parent_comment_id
    FROM comments WHERE id = ? AND item_id = ?
  `),
  deleteComment: db.prepare(`
    DELETE FROM comments WHERE id = ? AND item_id = ?
  `),
  detachCommentReplies: db.prepare(`
    UPDATE comments SET parent_comment_id = NULL WHERE parent_comment_id = ?
  `),
  insertRead: db.prepare(`
    INSERT OR IGNORE INTO article_reads(item_id, client_id, date_key)
    VALUES (?, ?, ?)
  `),
  incrementReads: db.prepare(`
    UPDATE interactions
    SET reads = reads + 1, updated_at = CURRENT_TIMESTAMP
    WHERE item_id = ?
  `),
  insertAccessClient: db.prepare(`
    INSERT OR IGNORE INTO access_clients(client_id, date_key) VALUES (?, ?)
  `),
  incrementAccessDay: db.prepare(`
    INSERT INTO access_daily(date_key, visit_count) VALUES (?, 1)
    ON CONFLICT(date_key) DO UPDATE SET visit_count = visit_count + 1
  `),
  incrementAccessTotal: db.prepare(`
    UPDATE settings
    SET setting_value = CAST(CAST(setting_value AS INTEGER) + 1 AS TEXT)
    WHERE setting_key = 'total_visits'
  `),
  accessDaily: db.prepare(`
    SELECT date_key, visit_count FROM access_daily ORDER BY date_key
  `),
  accessTotal: db.prepare(`
    SELECT CAST(setting_value AS INTEGER) AS total
    FROM settings WHERE setting_key = 'total_visits'
  `),
  todayAccess: db.prepare(`
    SELECT visit_count FROM access_daily WHERE date_key = ?
  `),
  resetAccessDay: db.prepare(`
    INSERT INTO access_daily(date_key, visit_count) VALUES (?, 0)
    ON CONFLICT(date_key) DO UPDATE SET visit_count = 0
  `),
  deleteAccessClients: db.prepare(`
    DELETE FROM access_clients WHERE date_key = ?
  `),
  changeAccessTotal: db.prepare(`
    UPDATE settings
    SET setting_value = CAST(MAX(0, CAST(setting_value AS INTEGER) - ?) AS TEXT)
    WHERE setting_key = 'total_visits'
  `),
  userByEmail: db.prepare(`
    SELECT id, email, display_name, password_hash, password_salt, email_verified, is_admin
    FROM users WHERE email = ?
  `),
  userById: db.prepare(`
    SELECT id, email, display_name, email_verified, is_admin
    FROM users WHERE id = ?
  `),
  mentionableUsers: db.prepare(`
    SELECT id, display_name FROM users ORDER BY id
  `),
  insertUser: db.prepare(`
    INSERT INTO users(email, display_name, password_hash, password_salt)
    VALUES (?, ?, ?, ?)
  `),
  subscribeRegisteredUser: db.prepare(`
    INSERT INTO mail_subscriptions(email, display_name, user_id, enabled, source)
    VALUES (?, ?, ?, ?, 'registered_user')
    ON CONFLICT(email) DO UPDATE SET
      display_name = excluded.display_name,
      user_id = excluded.user_id,
      source = 'registered_user',
      updated_at = CURRENT_TIMESTAMP
  `),
  usersForMailSeed: db.prepare(`
    SELECT id, email, display_name FROM users ORDER BY id
  `),
  updateUserName: db.prepare(`
    UPDATE users
    SET display_name = ?, updated_at = CURRENT_TIMESTAMP
    WHERE id = ?
  `),
  updateCommentNames: db.prepare(`
    UPDATE comments SET user_name = ? WHERE user_id = ?
  `),
  insertSession: db.prepare(`
    INSERT INTO sessions(token_hash, user_id, expires_at)
    VALUES (?, ?, ?)
  `),
  sessionUser: db.prepare(`
    SELECT u.id, u.email, u.display_name, u.email_verified, u.is_admin, s.expires_at
    FROM sessions s
    JOIN users u ON u.id = s.user_id
    WHERE s.token_hash = ? AND s.expires_at > ?
  `),
  touchSession: db.prepare(`
    UPDATE sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE token_hash = ?
  `),
  deleteSession: db.prepare(`
    DELETE FROM sessions WHERE token_hash = ?
  `),
  deleteExpiredSessions: db.prepare(`
    DELETE FROM sessions WHERE expires_at <= ?
  `),
  insertFavorite: db.prepare(`
    INSERT OR IGNORE INTO user_favorites(item_id, user_id) VALUES (?, ?)
  `),
  deleteFavorite: db.prepare(`
    DELETE FROM user_favorites WHERE item_id = ? AND user_id = ?
  `),
  userFavorites: db.prepare(`
    SELECT f.item_id FROM user_favorites f
    WHERE f.user_id = ?
      AND NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = f.item_id)
    ORDER BY f.created_at DESC
  `),
  userLikes: db.prepare(`
    SELECT l.item_id FROM user_likes l
    WHERE l.user_id = ?
      AND NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = l.item_id)
    ORDER BY l.created_at DESC
  `),
  userIrrelevant: db.prepare(`
    SELECT item_id FROM user_irrelevant WHERE user_id = ? ORDER BY created_at DESC
  `),
  userComments: db.prepare(`
    SELECT c.id, c.item_id, c.comment_text, c.created_at
    FROM comments c
    WHERE c.user_id = ?
      AND NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = c.item_id)
    ORDER BY c.id DESC
  `),
  claimComments: db.prepare(`
    UPDATE comments
    SET user_id = ?, user_name = ?
    WHERE client_id = ? AND user_id IS NULL
  `),
  commentLikeCount: db.prepare(`
    SELECT COUNT(*) AS count FROM comment_likes WHERE comment_id = ?
  `),
  hasCommentLike: db.prepare(`
    SELECT 1 AS found FROM comment_likes WHERE comment_id = ? AND user_id = ?
  `),
  insertCommentLike: db.prepare(`
    INSERT OR IGNORE INTO comment_likes(comment_id, user_id) VALUES (?, ?)
  `),
  deleteCommentLike: db.prepare(`
    DELETE FROM comment_likes WHERE comment_id = ? AND user_id = ?
  `),
  participantUsers: db.prepare(`
    SELECT user_id FROM comments WHERE item_id = ? AND user_id IS NOT NULL
    UNION SELECT user_id FROM user_favorites WHERE item_id = ?
    UNION SELECT user_id FROM user_likes WHERE item_id = ?
  `),
  insertNotification: db.prepare(`
    INSERT INTO notifications(user_id, actor_user_id, notification_type, item_id, comment_id)
    VALUES (?, ?, ?, ?, ?)
  `),
  deleteCommentLikeNotification: db.prepare(`
    DELETE FROM notifications
    WHERE notification_type = 'comment_like' AND comment_id = ? AND actor_user_id = ?
  `),
  notifications: db.prepare(`
    SELECT
      n.id,
      n.notification_type,
      n.item_id,
      n.comment_id,
      n.created_at,
      n.read_at,
      actor.display_name AS actor_name,
      c.comment_text
    FROM notifications n
    LEFT JOIN users actor ON actor.id = n.actor_user_id
    LEFT JOIN comments c ON c.id = n.comment_id
    WHERE n.user_id = ?
      AND NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = n.item_id)
    ORDER BY n.id DESC
    LIMIT ?
  `),
  unreadNotificationCount: db.prepare(`
    SELECT COUNT(*) AS count FROM notifications n
    WHERE n.user_id = ? AND n.read_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = n.item_id)
  `),
  markNotificationRead: db.prepare(`
    UPDATE notifications SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
    WHERE id = ? AND user_id = ?
  `),
  markAllNotificationsRead: db.prepare(`
    UPDATE notifications SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
    WHERE user_id = ?
  `),
  recentActivity: db.prepare(`
    SELECT
      c.id,
      c.item_id,
      c.comment_text,
      c.parent_comment_id,
      c.created_at,
      u.display_name,
      (SELECT COUNT(*) FROM comments all_comments WHERE all_comments.item_id = c.item_id) AS comment_count,
      (SELECT likes FROM interactions i WHERE i.item_id = c.item_id) AS like_count
    FROM comments c
    JOIN users u ON u.id = c.user_id
    WHERE NOT EXISTS (
      SELECT 1 FROM hidden_items h WHERE h.item_id = c.item_id
    )
    ORDER BY c.id DESC
    LIMIT ?
  `),
  userParticipation: db.prepare(`
    SELECT item_id, MAX(activity_at) AS activity_at
    FROM (
      SELECT item_id, created_at AS activity_at FROM comments WHERE user_id = ?
      UNION ALL
      SELECT item_id, created_at AS activity_at FROM user_likes WHERE user_id = ?
      UNION ALL
      SELECT item_id, created_at AS activity_at FROM user_favorites WHERE user_id = ?
    ) activity
    WHERE NOT EXISTS (SELECT 1 FROM hidden_items h WHERE h.item_id = activity.item_id)
    GROUP BY activity.item_id
    ORDER BY activity_at DESC
    LIMIT 200
  `),
  insertFeedback: db.prepare(`
    INSERT INTO feedback(user_id, category, message, item_id, page_url, item_kind, edition)
    VALUES (?, ?, ?, ?, ?, ?, ?)
  `),
  userFeedback: db.prepare(`
    SELECT id, category, message, item_id, page_url, status, created_at, item_kind, edition, admin_note, updated_at
    FROM feedback WHERE user_id = ? ORDER BY id DESC LIMIT 100
  `),
  markAdmin: db.prepare(`
    UPDATE users SET is_admin = 1 WHERE email = ?
  `),
  adminUsers: db.prepare(`
    SELECT
      u.id,
      u.email,
      u.display_name,
      u.is_admin,
      u.created_at,
      u.updated_at,
      MAX(v.last_seen_at) AS last_seen_at,
      COUNT(v.date_key) AS usage_days,
      (SELECT COUNT(*) FROM user_favorites f WHERE f.user_id = u.id) AS favorites,
      (SELECT COUNT(*) FROM user_likes l WHERE l.user_id = u.id) AS likes,
      (SELECT COUNT(*) FROM user_irrelevant r WHERE r.user_id = u.id) AS irrelevant,
      (SELECT COUNT(*) FROM comments c WHERE c.user_id = u.id) AS comments,
      (SELECT COUNT(*) FROM feedback fb WHERE fb.user_id = u.id) AS feedback
    FROM users u
    LEFT JOIN user_usage_daily v ON v.user_id = u.id
    GROUP BY u.id
    ORDER BY last_seen_at DESC, u.created_at DESC
  `),
  recordUserUsage: db.prepare(`
    INSERT INTO user_usage_daily(user_id, date_key) VALUES (?, ?)
    ON CONFLICT(user_id, date_key) DO UPDATE SET last_seen_at = CURRENT_TIMESTAMP
  `),
  adminFeedback: db.prepare(`
    SELECT
      f.id,
      f.category,
      f.message,
      f.item_id,
      f.page_url,
      f.status,
      f.created_at,
      f.item_kind, f.edition, f.admin_note, f.updated_at,
      u.display_name,
      u.email
    FROM feedback f
    JOIN users u ON u.id = f.user_id
    ORDER BY f.id DESC
    LIMIT 100
  `),
  adminHiddenItems: db.prepare(`
    SELECT h.item_id, h.reason, h.reason_code, h.item_kind, h.edition, h.source_url, h.created_at, h.updated_at,
           COALESCE(u.display_name, '') AS created_by_name,
           COALESCE(u.email, '') AS created_by_email
    FROM hidden_items h
    LEFT JOIN users u ON u.id = h.created_by
    ORDER BY h.updated_at DESC
    LIMIT 100
  `),
  mailingList: db.prepare(`
    SELECT id, email, display_name, user_id, enabled, source, created_at, updated_at
    FROM mail_subscriptions
    ORDER BY enabled DESC, source DESC, email
  `),
  activeMailingList: db.prepare(`
    SELECT email, display_name, source
    FROM mail_subscriptions
    WHERE enabled = 1
    ORDER BY email
  `),
  mailingSubscriptionByEmail: db.prepare(`
    SELECT id, enabled FROM mail_subscriptions WHERE email = ?
  `),
  insertManualMailSubscription: db.prepare(`
    INSERT INTO mail_subscriptions(email, display_name, enabled, source)
    VALUES (?, ?, 1, 'manual')
  `),
  setMailSubscriptionEnabled: db.prepare(`
    UPDATE mail_subscriptions
    SET enabled = ?, updated_at = CURRENT_TIMESTAMP
    WHERE id = ?
  `),
  deleteManualMailSubscription: db.prepare(`
    DELETE FROM mail_subscriptions
    WHERE id = ? AND source = 'manual' AND user_id IS NULL
  `),
};

const sharedIdentity = SHARED_IDENTITY ? require("./shared-identity").openSharedIdentity({
  identityDbFile: IDENTITY_DB_FILE, exteriorDbFile: EXTERIOR_DB_FILE, edition: EDITION, localDbFile: DB_FILE,
}) : null;
const releaseHistory = sharedIdentity?.releaseHistory || require("./shared-identity").releaseHistoryStore(db);
for (const email of ADMIN_EMAILS) statements.markAdmin.run(email);
for (const user of statements.usersForMailSeed.all()) {
  statements.subscribeRegisteredUser.run(user.email, user.display_name, user.id, IS_EXTERIOR ? 0 : 1);
}

function log(message) {
  const line = `${new Date().toISOString()} ${message}\n`;
  process.stdout.write(line);
  try {
    fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });
    fs.appendFileSync(LOG_FILE, line, "utf8");
  } catch (_) {
    // Serving must continue if file logging is temporarily unavailable.
  }
}

function normalizeAddress(address) {
  const normalized = String(address || "").trim().replace(/^::ffff:/, "");
  const bracketedIpv6 = normalized.match(/^\[([^\]]+)\](?::\d+)?$/);
  if (bracketedIpv6) return bracketedIpv6[1];
  const ipv4WithPort = normalized.match(/^(\d{1,3}(?:\.\d{1,3}){3}):\d+$/);
  return ipv4WithPort ? ipv4WithPort[1] : normalized;
}

function ipv4ToInt(address) {
  const parts = address.split(".");
  if (
    parts.length !== 4 ||
    parts.some((part) => !/^\d{1,3}$/.test(part) || Number(part) > 255)
  ) {
    return null;
  }
  return parts.reduce(
    (result, part) => ((result << 8) | Number(part)) >>> 0,
    0,
  );
}

function addressMatches(address, rule) {
  if (!rule.includes("/")) {
    return address.toLowerCase() === normalizeAddress(rule).toLowerCase();
  }
  const [network, bitsText] = rule.split("/");
  const bits = Number(bitsText);
  const addressInt = ipv4ToInt(address);
  const networkInt = ipv4ToInt(network);
  if (addressInt === null || networkInt === null || bits < 0 || bits > 32) {
    return false;
  }
  const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
  return (addressInt & mask) === (networkInt & mask);
}

function isAllowedClient(address) {
  const normalized = normalizeAddress(address);
  return ALLOWED_CLIENTS.some((rule) => addressMatches(normalized, rule));
}

function clientAddress(request) {
  const socketAddress = normalizeAddress(request.socket.remoteAddress);
  const trustedProxy = TRUSTED_PROXIES.some((rule) =>
    addressMatches(socketAddress, rule),
  );
  if (trustedProxy && request.headers["x-forwarded-for"]) {
    return normalizeAddress(
      String(request.headers["x-forwarded-for"]).split(",")[0].trim(),
    );
  }
  return socketAddress;
}

function activeRelease() {
  try {
    const releaseId = fs.readFileSync(ACTIVE_RELEASE_FILE, "utf8").trim();
    if (!/^[0-9a-f]{7,40}$/i.test(releaseId)) {
      return null;
    }
    const releaseDir = path.join(RELEASES_DIR, releaseId);
    return fs.statSync(releaseDir).isDirectory()
      ? { releaseId, releaseDir }
      : null;
  } catch (_) {
    return null;
  }
}

function commonHeaders(extraHeaders = {}) {
  return {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "SAMEORIGIN",
    ...extraHeaders,
  };
}

function send(response, status, body, contentType, extraHeaders = {}) {
  response.writeHead(status, {
    "Content-Type": contentType,
    ...commonHeaders(extraHeaders),
  });
  response.end(body);
}

function sendJson(response, status, value, extraHeaders = {}) {
  send(
    response,
    status,
    JSON.stringify(value),
    "application/json; charset=utf-8",
    {
      "Cache-Control": "no-store",
      ...extraHeaders,
    },
  );
}

function apiError(response, status, code, message) {
  sendJson(response, status, { error: { code, message } });
}

function jstDateKey() {
  const date = new Date(Date.now() + 9 * 60 * 60 * 1000);
  return [
    date.getUTCFullYear(),
    String(date.getUTCMonth() + 1).padStart(2, "0"),
    String(date.getUTCDate()).padStart(2, "0"),
  ].join("-");
}

function validItemId(value) {
  return typeof value === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(value);
}

function validImageUrl(value) {
  if (typeof value !== "string" || value.length < 8 || value.length > 2048) return false;
  try {
    const url = new URL(value);
    return (
      (url.protocol === "http:" || url.protocol === "https:") &&
      !url.username &&
      !url.password
    );
  } catch (_) {
    return false;
  }
}

function validClientId(value) {
  return typeof value === "string" && /^[A-Za-z0-9_-]{16,100}$/.test(value);
}

function normalizeEmail(value) {
  return String(value || "").trim().toLowerCase();
}

function validEmail(value) {
  return (
    value.length >= 5 &&
    value.length <= 254 &&
    /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)
  );
}

function validDisplayName(value) {
  return (
    typeof value === "string" &&
    value.trim().length >= 1 &&
    value.trim().length <= 40 &&
    !/[\u0000-\u001f\u007f]/.test(value)
  );
}

function mailingListPayload() {
  const recipients = statements.mailingList.all().map((row) => ({
    id: Number(row.id),
    email: row.email,
    displayName: row.display_name || "",
    userId: row.user_id == null ? null : Number(row.user_id),
    enabled: Boolean(row.enabled),
    source: row.source,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
  }));
  return {
    activeCount: recipients.filter((recipient) => recipient.enabled).length,
    recipients,
  };
}

function validSubscriptionChoices(value) {
  return value && typeof value === "object" && !Array.isArray(value)
    && typeof value.interior === "boolean" && typeof value.exterior === "boolean"
    && Object.keys(value).every((key) => ["interior", "exterior"].includes(key));
}

function validPassword(value) {
  return typeof value === "string" && value.length >= 8 && value.length <= 128;
}

function hashPassword(password, salt = crypto.randomBytes(16).toString("base64")) {
  return {
    salt,
    hash: crypto.scryptSync(password, salt, 64).toString("base64"),
  };
}

function verifyPassword(password, salt, expectedHash) {
  try {
    const actual = Buffer.from(hashPassword(password, salt).hash, "base64");
    const expected = Buffer.from(expectedHash, "base64");
    return actual.length === expected.length && crypto.timingSafeEqual(actual, expected);
  } catch (_) {
    return false;
  }
}

function tokenHash(token) {
  return crypto.createHash("sha256").update(token).digest("hex");
}

function parseCookies(request) {
  const result = {};
  for (const part of String(request.headers.cookie || "").split(";")) {
    const separator = part.indexOf("=");
    if (separator < 1) continue;
    const name = part.slice(0, separator).trim();
    const value = part.slice(separator + 1).trim();
    try {
      result[name] = decodeURIComponent(value);
    } catch (_) {
      result[name] = value;
    }
  }
  return result;
}

function requestUsesHttps(request) {
  return (
    request.socket.encrypted ||
    String(request.headers["x-forwarded-proto"] || "").toLowerCase() === "https" ||
    Boolean(request.headers["x-arr-ssl"])
  );
}

function sessionCookie(token, request, maxAge = SESSION_MAX_AGE_SECONDS) {
  const attributes = [
    `${SESSION_COOKIE}=${encodeURIComponent(token)}`,
    `Path=${SHARED_IDENTITY ? "/" : `${BASE_PATH}/`}`,
    "HttpOnly",
    "SameSite=Lax",
    `Max-Age=${maxAge}`,
  ];
  if (requestUsesHttps(request)) attributes.push("Secure");
  return attributes.join("; ");
}

function publicUser(row) {
  const identity = sharedIdentity?.byEmail(row.email);
  const subscriptions = identity ? sharedIdentity.subscriptions(row.email) : null;
  return {
    ...(identity ? { identityId: Number(identity.id), subscriptions } : {}),
    id: Number(row.id),
    email: row.email,
    displayName: row.display_name,
    emailVerified: Boolean(row.email_verified),
    isAdmin: Boolean(identity ? identity.is_admin : row.is_admin),
    mailSubscribed: subscriptions ? subscriptions[EDITION] : Boolean(statements.mailingSubscriptionByEmail.get(row.email)?.enabled),
  };
}

function authenticatedUser(request) {
  if (request.authChecked) return request.authUser || null;
  request.authChecked = true;
  const token = parseCookies(request)[SESSION_COOKIE];
  if (!token || token.length > 256) return null;
  const hash = tokenHash(token);
  const identity = sharedIdentity?.sessionUser(hash, new Date().toISOString());
  const row = sharedIdentity ? (identity && sharedIdentity.localUser(identity)) : statements.sessionUser.get(hash, new Date().toISOString());
  if (!row) return null;
  if (sharedIdentity) sharedIdentity.touchSession(hash);
  else statements.touchSession.run(hash);
  request.authTokenHash = hash;
  request.authUser = publicUser(row);
  return request.authUser;
}

function requireUser(request, response) {
  const user = authenticatedUser(request);
  if (!user) {
    apiError(response, 401, "authentication_required", "Login is required.");
    return null;
  }
  return user;
}

function requireAdmin(request, response) {
  const user = requireUser(request, response);
  if (!user) return null;
  if (!user.isAdmin) {
    apiError(response, 403, "administrator_required", "Administrator access is required.");
    return null;
  }
  return user;
}

function createSession(userId, request, response) {
  const token = crypto.randomBytes(32).toString("base64url");
  const expiresAt = new Date(
    Date.now() + SESSION_MAX_AGE_SECONDS * 1000,
  ).toISOString();
  if (sharedIdentity) sharedIdentity.createSession(tokenHash(token), userId, expiresAt);
  else {
    statements.deleteExpiredSessions.run(new Date().toISOString());
    statements.insertSession.run(tokenHash(token), userId, expiresAt);
  }
  response.setHeader("Set-Cookie", sessionCookie(token, request));
}

function authRateLimited(request, action) {
  const key = `${action}:${clientAddress(request)}`;
  const now = Date.now();
  const previous = authAttempts.get(key) || [];
  const recent = previous.filter((timestamp) => now - timestamp < AUTH_ATTEMPT_WINDOW_MS);
  recent.push(now);
  authAttempts.set(key, recent);
  return recent.length > AUTH_ATTEMPT_LIMIT;
}

function claimClientActivity(user, clientId, favoriteIds = []) {
  if (!validClientId(clientId)) return;
  withTransaction(() => {
    for (const row of statements.clientLikes.all(clientId)) {
      statements.ensureInteraction.run(row.item_id);
      const alreadyLiked = Boolean(
        statements.hasUserLike.get(row.item_id, user.id),
      );
      if (alreadyLiked) statements.changeLikes.run(-1, row.item_id);
      else statements.insertUserLike.run(row.item_id, user.id);
      statements.deleteLike.run(row.item_id, clientId);
    }
    statements.claimComments.run(user.id, user.displayName, clientId);
    for (const itemId of favoriteIds) {
      if (validItemId(itemId)) statements.insertFavorite.run(itemId, user.id);
    }
  });
}

function readJson(request, maxBytes = 16 * 1024) {
  return new Promise((resolve, reject) => {
    let body = "";
    request.setEncoding("utf8");
    request.on("data", (chunk) => {
      body += chunk;
      if (Buffer.byteLength(body, "utf8") > maxBytes) {
        reject(Object.assign(new Error("Request body is too large."), { status: 413 }));
        request.destroy();
      }
    });
    request.on("end", () => {
      try {
        resolve(body ? JSON.parse(body) : {});
      } catch (_) {
        reject(Object.assign(new Error("Invalid JSON body."), { status: 400 }));
      }
    });
    request.on("error", reject);
  });
}

function withTransaction(action) {
  db.exec("BEGIN IMMEDIATE");
  try {
    const result = action();
    db.exec("COMMIT");
    return result;
  } catch (error) {
    db.exec("ROLLBACK");
    throw error;
  }
}

function commentsFor(itemId, clientId, user = null) {
  return statements.comments.all(itemId).map((comment) => ({
    id: Number(comment.id),
    parentId: comment.parent_comment_id ? Number(comment.parent_comment_id) : null,
    user: comment.user_name,
    text: comment.comment_text,
    copilotAnswer: publicCopilotAnswers.publicAnswer(Number(comment.id)),
    createdAt: comment.created_at,
    date: new Date(
      String(comment.created_at).includes("T")
        ? comment.created_at
        : `${String(comment.created_at).replace(" ", "T")}Z`,
    ).toLocaleDateString("ja-JP", { timeZone: "Asia/Tokyo" }),
    likes: Number(statements.commentLikeCount.get(comment.id)?.count || 0),
    liked: Boolean(
      user && statements.hasCommentLike.get(comment.id, user.id),
    ),
    canDelete: user
      ? Number(comment.user_id) === user.id
      : !comment.user_id && (!comment.client_id || comment.client_id === clientId),
  }));
}

function notificationPayload(userId, limit = 30) {
  const safeLimit = Math.max(1, Math.min(100, Number(limit) || 30));
  return {
    unreadCount: Number(
      statements.unreadNotificationCount.get(userId)?.count || 0,
    ),
    notifications: statements.notifications.all(userId, safeLimit).map((row) => ({
      id: Number(row.id),
      type: row.notification_type,
      itemId: row.item_id,
      commentId: row.comment_id ? Number(row.comment_id) : null,
      actorName: row.actor_name || "ユーザー",
      text: row.comment_text || "",
      createdAt: row.created_at,
      read: Boolean(row.read_at),
    })),
  };
}

function mentionedUserIds(text, actorId) {
  const body = String(text || "");
  return statements.mentionableUsers
    .all()
    .filter((row) => Number(row.id) !== actorId)
    .filter((row) => body.includes(`@${row.display_name}`))
    .map((row) => Number(row.id));
}

function notifyCommentParticipants(
  itemId,
  commentId,
  actor,
  parentComment,
  mentionUserIds = [],
) {
  const recipients = new Set(
    statements.participantUsers
      .all(itemId, itemId, itemId)
      .map((row) => Number(row.user_id))
      .filter((userId) => userId && userId !== actor.id),
  );
  const notified = new Set();

  const parentUserId = Number(parentComment?.user_id || 0);
  if (parentUserId && parentUserId !== actor.id) {
    statements.insertNotification.run(
      parentUserId,
      actor.id,
      "comment_reply",
      itemId,
      commentId,
    );
    notified.add(parentUserId);
    recipients.delete(parentUserId);
  }

  for (const userId of new Set(mentionUserIds)) {
    if (!userId || userId === actor.id || notified.has(userId)) continue;
    statements.insertNotification.run(
      userId,
      actor.id,
      "mention",
      itemId,
      commentId,
    );
    notified.add(userId);
    recipients.delete(userId);
  }

  for (const userId of recipients) {
    if (notified.has(userId)) continue;
    statements.insertNotification.run(
      userId,
      actor.id,
      "article_comment",
      itemId,
      commentId,
    );
  }
}

function interactionFor(itemId, clientId, includeComments = true, user = null) {
  statements.ensureInteraction.run(itemId);
  const row = statements.interaction.get(itemId);
  const hidden = statements.hiddenItem.get(itemId);
  const imageOverride = statements.itemImageOverride.get(itemId);
  const value = {
    likes: Number(row?.likes || 0),
    comments: Number(row?.comments || 0),
    reads: Number(row?.reads || 0),
    liked: user
      ? Boolean(statements.hasUserLike.get(itemId, user.id))
      : validClientId(clientId)
        ? Boolean(statements.hasLike.get(itemId, clientId))
        : false,
    likedBy: statements.likeUsers.all(itemId).map((row) => row.display_name),
    irrelevant: Number(statements.irrelevantCount.get(itemId)?.count || 0),
    markedIrrelevant: Boolean(
      user && statements.hasUserIrrelevant.get(itemId, user.id),
    ),
    hidden: Boolean(hidden),
    hiddenReason: hidden?.reason || "",
    hiddenReasonCode: hidden?.reason_code || "",
    hiddenBy: hidden?.created_by_name || "",
    hiddenAt: hidden?.updated_at || "",
    imageUrlOverride: imageOverride?.image_url || "",
    imageUrlsOverride: overrideImages(imageOverride),
  };
  if (includeComments) {
    value.commentItems = commentsFor(itemId, clientId, user);
  }
  return value;
}

function allInteractions(user = null) {
  const result = {};
  for (const row of statements.interactions.all()) {
    result[row.item_id] = {
      likes: Number(row.likes || 0),
      comments: Number(row.comments || 0),
      reads: Number(row.reads || 0),
      likedBy: [],
      irrelevant: 0,
      markedIrrelevant: false,
      hidden: false,
      hiddenReason: "",
      hiddenBy: "",
      hiddenAt: "",
      imageUrlOverride: "",
      imageUrlsOverride: [],
    };
  }
  for (const row of statements.allLikeUsers.all()) {
    if (result[row.item_id]) result[row.item_id].likedBy.push(row.display_name);
  }
  for (const row of statements.allIrrelevantCounts.all()) {
    if (result[row.item_id]) result[row.item_id].irrelevant = Number(row.count || 0);
  }
  for (const row of statements.allHiddenItems.all()) {
    if (!result[row.item_id]) continue;
    result[row.item_id].hidden = true;
    result[row.item_id].hiddenReason = row.reason;
    result[row.item_id].hiddenReasonCode = row.reason_code;
    result[row.item_id].hiddenBy = row.created_by_name;
    result[row.item_id].hiddenAt = row.updated_at;
  }
  for (const row of statements.allItemImageOverrides.all()) {
    if (result[row.item_id]) {
      result[row.item_id].imageUrlOverride = row.image_url;
      result[row.item_id].imageUrlsOverride = overrideImages(row);
    }
  }
  if (user) {
    for (const row of statements.userIrrelevant.all(user.id)) {
      if (result[row.item_id]) result[row.item_id].markedIrrelevant = true;
    }
  }
  return result;
}

function accessStats() {
  const daily = {};
  for (const row of statements.accessDaily.all()) {
    daily[row.date_key] = Number(row.visit_count || 0);
  }
  return {
    total: Number(statements.accessTotal.get()?.total || 0),
    daily,
  };
}

function assertSameOrigin(request, response) {
  const origin = request.headers.origin;
  if (!origin) return true;
  try {
    if (new URL(origin).host === request.headers.host) return true;
  } catch (_) {
    // Invalid origins are rejected below.
  }
  apiError(response, 403, "origin_rejected", "Cross-origin writes are not allowed.");
  return false;
}

function editionUsageStats() {
  const today = jstDateKey();
  const startDate = (days) => new Date(Date.parse(`${today}T00:00:00Z`) - (days - 1) * 86400000).toISOString().slice(0, 10);
  const access = accessStats();
  const usage = db.prepare(`SELECT date_key, COUNT(*) AS users FROM user_usage_daily
    WHERE date_key BETWEEN ? AND ? GROUP BY date_key`).all(startDate(30), today);
  const usersByDay = Object.fromEntries(usage.map(row => [row.date_key, Number(row.users)]));
  const period = (days) => {
    const from = startDate(days);
    return {
      from, through: today,
      users: Number(db.prepare('SELECT COUNT(DISTINCT user_id) AS n FROM user_usage_daily WHERE date_key BETWEEN ? AND ?').get(from, today).n),
      visits: Object.entries(access.daily).reduce((sum, [date, count]) => sum + (date >= from && date <= today ? count : 0), 0),
    };
  };
  return {
    startedAt: db.prepare("SELECT setting_value FROM settings WHERE setting_key = 'edition_usage_started_at'").get().setting_value,
    today: period(1), last7Days: period(7), last30Days: period(30),
    totalVisits: access.total,
    daily: Array.from({ length: 30 }, (_, index) => {
      const date = startDate(index + 1);
      return { date, users: usersByDay[date] || 0, visits: access.daily[date] || 0 };
    }),
  };
}

function feedbackPayload(row) {
  return {
    id: Number(row.id), category: row.category, message: row.message,
    itemId: row.item_id, itemKind: row.item_kind, edition: row.edition,
    pageUrl: row.page_url, status: row.status, adminNote: row.admin_note || "",
    createdAt: row.created_at, updatedAt: row.updated_at || row.created_at,
    ...(row.display_name === undefined ? {} : { displayName: row.display_name }),
  };
}

function hiddenPayload(row) {
  return { itemId: row.item_id, itemKind: row.item_kind, edition: row.edition,
    reasonCode: row.reason_code, reason: row.reason, sourceUrl: row.source_url || "",
    createdAt: row.created_at, updatedAt: row.updated_at, createdByName: row.created_by_name || "" };
}

function boundedInteger(value, fallback, maximum) {
  const number = Number(value);
  return Number.isSafeInteger(number) && number >= 1 ? Math.min(number, maximum) : fallback;
}

function itemKindFor(itemId) {
  return /^(?:idea-)?\d+$/.test(String(itemId)) ? "idea" : "news";
}

function appendModerationEvent(row, action, actorId) {
  db.prepare(`INSERT INTO moderation_events
    (edition,item_id,item_kind,action,reason_code,reason,source_url,actor_user_id)
    VALUES (?,?,?,?,?,?,?,?)`).run(EDITION, row.item_id, row.item_kind, action,
      row.reason_code, row.reason, row.source_url || "", actorId);
}

function selectionPoliciesPayload() {
  const rows = new Map(db.prepare("SELECT * FROM selection_policy_approvals").all().map(row => [row.policy_key, row]));
  return {
    edition: EDITION,
    policies: POLICY_PRESETS.map(preset => {
      const row = rows.get(preset.key);
      return { ...preset, enabled: Boolean(row.enabled), reviewStatus: row.review_status,
        updatedAt: row.updated_at, version: Number(row.version), source: row.source, adminNote: row.admin_note };
    }),
    history: db.prepare(`SELECT e.*, u.display_name AS actor_name FROM selection_policy_events e
      LEFT JOIN users u ON u.id=e.actor_user_id ORDER BY e.id DESC LIMIT 20`).all().map(row => ({
        id: Number(row.id), key: row.policy_key, enabled: Boolean(row.enabled), reviewStatus: row.review_status,
        adminNote: row.admin_note, actorName: row.actor_name || "", source: row.source, eventAt: row.event_at,
      })),
  };
}

function moderationPayload(params) {
  const reasonCode = params.get("reasonCode") || "";
  const where = reasonCode ? " WHERE h.reason_code = ?" : "";
  const args = reasonCode ? [reasonCode] : [];
  const pageSize = boundedInteger(params.get("pageSize"), 20, 50);
  const hiddenPage = boundedInteger(params.get("hiddenPage"), 1, 100000);
  const historyPage = boundedInteger(params.get("historyPage"), 1, 100000);
  const weeks = boundedInteger(params.get("weeks"), 12, 52);
  const hidden = db.prepare(`SELECT h.*,u.display_name AS created_by_name FROM hidden_items h
    LEFT JOIN users u ON u.id=h.created_by${where} ORDER BY h.updated_at DESC,h.item_id LIMIT ? OFFSET ?`)
    .all(...args, pageSize, (hiddenPage - 1) * pageSize).map(hiddenPayload);
  const history = db.prepare(`SELECT h.*,u.display_name AS actor_name FROM moderation_events h
    LEFT JOIN users u ON u.id=h.actor_user_id${where} ORDER BY h.id DESC LIMIT ? OFFSET ?`)
    .all(...args, pageSize, (historyPage - 1) * pageSize).map(row => ({
      id: Number(row.id), itemId: row.item_id, itemKind: row.item_kind, edition: row.edition,
      action: row.action, reasonCode: row.reason_code, reason: row.reason, sourceUrl: row.source_url,
      actorName: row.actor_name || "", eventAt: row.event_at, recordedAt: row.recorded_at,
      legacyCreatedAt: row.legacy_created_at, legacyUpdatedAt: row.legacy_updated_at,
    }));
  const weekly = db.prepare(`SELECT date(event_at,'+9 hours',printf('-%d days',
    (CAST(strftime('%w',event_at,'+9 hours') AS INTEGER)+6)%7)) AS week_start,
    SUM(action='hide') AS hide, SUM(action='reason_changed') AS changed,
    SUM(action='restore') AS restore, SUM(action='legacy_snapshot') AS legacy
    FROM moderation_events WHERE event_at >= datetime('now',?) GROUP BY week_start ORDER BY week_start DESC`)
    .all(`-${weeks * 7} days`).map(row => ({weekStart: row.week_start, hide: Number(row.hide),
      reasonChanged: Number(row.changed), restore: Number(row.restore), legacySnapshot: Number(row.legacy)}));
  return { edition: EDITION, reasonCodes: REMOVAL_REASONS,
    summary: { hiddenCount: Number(db.prepare("SELECT COUNT(*) AS n FROM hidden_items").get().n),
      eventCount: Number(db.prepare("SELECT COUNT(*) AS n FROM moderation_events").get().n) },
    reasonCounts: db.prepare("SELECT reason_code,COUNT(*) AS n FROM hidden_items GROUP BY reason_code").all()
      .map(row => ({ reasonCode: row.reason_code, count: Number(row.n) })), weekly,
    hidden: {items: hidden, total: Number(db.prepare(`SELECT COUNT(*) AS n FROM hidden_items h${where}`).get(...args).n), page: hiddenPage, pageSize},
    history: {items: history, total: Number(db.prepare(`SELECT COUNT(*) AS n FROM moderation_events h${where}`).get(...args).n), page: historyPage, pageSize},
  };
}

let copilotService;
const publicCopilotAnswers = require('./copilot-comment-answers').createStore({
  db, readJob: (user, id) => getCopilotService().getJob(user, id),
});
let copilotArticles = {release: null, rows: []};
function copilotCatalog(includePolicy = false) {
  const release = activeRelease();
  if (!release) throw Object.assign(new Error(), {safeCode:'NO_NEWS'});
  if (copilotArticles.release !== release.releaseId) {
    const sandbox = {window:{}};
    require('node:vm').runInNewContext(fs.readFileSync(path.join(release.releaseDir,'news_data.js'),'utf8'),sandbox,{timeout:3000});
    const html = fs.readFileSync(path.join(release.releaseDir,'index.html'),'utf8');
    const rows = sandbox.window.LOADED_NEWS_DATA || [];
    const match = html.match(/const NEW_DATE_RANGE_OVERRIDE = \{ start: "(\d{4}-\d{2}-\d{2})", end: "(\d{4}-\d{2}-\d{2})" \}/);
    const latest = rows.map(r => r.date).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d || '')).sort().at(-1);
    let range = match ? {start:match[1],end:match[2]} : {start:latest,end:latest},newIds;
    if (EDITION === 'exterior') {
      let status;try {status=JSON.parse(fs.readFileSync(path.join(release.releaseDir,'publication_status.json'),'utf8'));} catch {}
      newIds = status?.selected_news_ids || [];
      range = {start:status?.issue_date || '',end:status?.issue_date || ''};
    }
    copilotArticles = {release:release.releaseId,rows,range,newIds};
  }
  if (includePolicy && !copilotArticles.policyRows) {
    const sandbox = {window:{}};
    for (const file of ['dailynews_policy.js', 'policy_data.js', 'policy_highlights.js']) {
      const filename = path.join(release.releaseDir, file);
      if (fs.existsSync(filename)) require('node:vm').runInNewContext(fs.readFileSync(filename,'utf8'),sandbox,{timeout:3000});
    }
    copilotArticles.policyRows = Array.from(sandbox.window.DailyNewsPolicy?.articles().values() || [], card => ({
      ...card, desc: [card.stage, card.summary, card.question && `TGで確認したいこと：${card.question}`].filter(Boolean).join(' ')
    }));
  }
  const hidden = new Set(db.prepare('SELECT item_id FROM hidden_items').all().map(r => r.item_id));
  const visible = r => !hidden.has(r.id) && !r.duplicateOf;
  return {...copilotArticles, rows:copilotArticles.rows.filter(visible), policyRows: includePolicy ? (copilotArticles.policyRows || []).filter(visible) : []};
}
function getCopilotService() {
  if (copilotService) return copilotService;
  copilotService = require('./copilot-client').createClient({
    configFile: path.join(IDENTITY_DB_FILE ? path.dirname(IDENTITY_DB_FILE) : DATA_DIR, 'copilot-worker.json'),
    edition: EDITION,
    article: itemId => copilotCatalog().rows.find(row => row.id === itemId),
    question: input => require('./copilot-context').buildQuestion(input,copilotCatalog(['article','report-article'].includes(input.scope) && input.itemId?.startsWith('policy-')),EDITION),
    comment: (itemId, id) => db.prepare('SELECT comment_text FROM comments WHERE id=? AND item_id=?').get(id, itemId),
  });
  return copilotService;
}
function copilotSecureRequest(request) {
  const peer = String(request.socket.remoteAddress || '').replace(/^::ffff:/, '');
  return !!request.socket.encrypted || (TRUSTED_PROXIES.includes(peer) && requestUsesHttps(request));
}
function copilotConnectionAllowed(request) {
  const peer = normalizeAddress(request.socket.remoteAddress);
  // ARR appends the actual client at the right edge; do not trust an earlier
  // client-supplied address for this HTTP sign-in exception.
  const source = TRUSTED_PROXIES.includes(peer) && request.headers['x-forwarded-for']
    ? normalizeAddress(String(request.headers['x-forwarded-for']).split(',').at(-1).trim()) : peer;
  return copilotSecureRequest(request) || (copilotIntranetHttpSignIn &&
    COPILOT_HTTP_CLIENTS.some(rule => addressMatches(source, rule)));
}
async function handleCopilot(request, response, requestUrl) {
  const user = requireUser(request, response); if (!user) return;
  try {
    if (!['GET','POST','DELETE'].includes(request.method)) throw Object.assign(new Error(), {safeCode:'INVALID_REQUEST'});
    if (request.method !== 'GET') {
      const expected = `${copilotSecureRequest(request) ? 'https' : 'http'}://${request.headers.host}`;
      if (request.headers.origin !== expected || (request.method === 'POST' && !String(request.headers['content-type'] || '').startsWith('application/json'))) {
        apiError(response,403,'origin_required','同じページから操作してください。'); return;
      }
    }
    const route = requestUrl.pathname.slice('/api/copilot'.length);
    if (route.startsWith('/connection') && !copilotConnectionAllowed(request)) {
      apiError(response,426,'https_required','Microsoftへの接続はHTTPS画面で行ってください。');return;
    }
    const service = getCopilotService();let result;
    if (route === '/account' && request.method === 'GET') result=await service.accountStatus(user);
    else if (route === '/account' && request.method === 'DELETE') result=await service.disconnect(user);
    else if (route === '/connection' && request.method === 'POST') result=await service.begin(user);
    else if (/^\/connection\/[a-f0-9-]+$/.test(route) && request.method === 'DELETE') result=await service.cancel(user,route.split('/')[2]);
    else if (/^\/connection\/[a-f0-9-]+\/frame$/.test(route) && request.method === 'GET') result=await service.frame(user,route.split('/')[2]);
    else if (/^\/connection\/[a-f0-9-]+\/action$/.test(route) && request.method === 'POST') result=await service.action(user,route.split('/')[2],await readJson(request,4096));
    else if (route === '/current' && request.method === 'GET') result={job:await service.current(user,requestUrl.searchParams.get('itemId'),Number(requestUrl.searchParams.get('commentId')))};
    else if (/^\/jobs\/[a-f0-9]{64}$/.test(route) && request.method === 'GET') result={job:await service.getJob(user,route.split('/')[2])};
    else if (/^\/jobs\/[a-f0-9]{64}\/report-recover$/.test(route) && request.method==='POST' && EDITION==='interior') {
      if(Object.keys(await readJson(request,256)).length)throw Object.assign(new Error(),{safeCode:'INVALID_REQUEST'});
      result={job:await service.recoverReport(user,route.split('/')[2])};
    }
    else if (/^\/jobs\/[a-f0-9]{64}\/report-sources\/\d{1,2}$/.test(route) && request.method==='GET' && EDITION==='interior') {
      if(!copilotSecureRequest(request)){apiError(response,426,'https_required','出典PDFはHTTPSで開いてください。');return;}
      const [, ,id, ,index]=route.split('/');
      let raw;
      try{raw=await service.reportSource(user,id,Number(index));}
      catch(e){
        const busy=e.safeCode==='BUSY';
        const message=busy?'別の質問を処理中です。少し待ってから出典を開いてください。':'本人の接続で引用先を確認できませんでした。吹き出しの「公式RAGで会話を開く」から出典を確認できます。';
        send(response,busy?409:404,message,'text/plain; charset=utf-8',{'Cache-Control':'private, no-store'});return;
      }
      const url=new URL(raw);
      if(url.origin!=='https://s3.amazonaws.com'||url.username||url.password||
          !url.pathname.startsWith('/prod-tgrag-app-document-bucket/ie-dev/iid-consultant/')||
          !/\.(?:pdf|xlsx|docx|pptx)$/i.test(url.pathname)||
          (url.hash&&!/^#page=[1-9]\d*$/.test(url.hash)))throw Object.assign(new Error(),{safeCode:'REPORT_SOURCE_UNAVAILABLE'});
      response.writeHead(303,{Location:url.href,'Cache-Control':'private, no-store','Referrer-Policy':'no-referrer'});response.end();return;
    }
    else if (/^\/jobs\/[a-f0-9]{64}\/publish$/.test(route) && request.method === 'POST') {
      const body=await readJson(request,256);
      if(Object.keys(body).length)throw Object.assign(new Error(),{safeCode:'INVALID_REQUEST'});
      const job=await service.getJob(user,route.split('/')[2]);
      const c=job&&!job.scope&&statements.findComment.get(job.commentId,job.itemId);
      if(!c||Number(c.user_id)!==user.id)throw Object.assign(new Error(),{safeCode:'NOT_FOUND'});
      const current=await service.current(user,job.itemId,job.commentId);
      if(current?.id!==job.id)throw Object.assign(new Error(),{safeCode:'STALE_QUESTION'});
      publicCopilotAnswers.publish(user,job);result={job};
    }
    else if (/^\/jobs\/[a-f0-9]{64}\/retry$/.test(route) && request.method === 'POST') {
      const body=await readJson(request,256);
      if(Object.keys(body).some(k=>k!=='createdAt')||typeof body.createdAt!=='string'||body.createdAt.length>40)throw Object.assign(new Error(),{safeCode:'INVALID_REQUEST'});
      result={job:await service.retry(user,route.split('/')[2],body.createdAt)};
    }
    else if (route === '/questions' && request.method === 'POST') {
      const input=require('./copilot-context').validateQuestion(await readJson(request,8192));
      if(require('./copilot-context').reportScope(input.scope)&&EDITION!=='interior')throw Object.assign(new Error(),{safeCode:'NOT_FOUND'});
      result={job:await service.submitQuestion(user,input)};
    }
    else if (route === '/jobs' && request.method === 'POST') {
      const body=await readJson(request,1024);
      if(Object.keys(body).some(key=>!['itemId','commentId'].includes(key)))throw Object.assign(new Error(),{safeCode:'INVALID_REQUEST'});
      try {result={job:await service.submit(user,body.itemId,body.commentId)};}
      catch(error){publicCopilotAnswers.failed(user,body.itemId,body.commentId);throw error;}
    } else {apiError(response,404,'not_found','見つかりません。');return;}
    if(result?.job)result.job.publicCommentAnswer=publicCopilotAnswers.record(user,result.job);
    sendJson(response,200,result);
  } catch(error) {
    // Sign-in actions may contain credentials. Never log request bodies or provider errors.
    const code=error.safeCode || 'CONNECTION_FAILED';
    apiError(response,code==='NOT_FOUND'?404:code==='INVALID_REQUEST'||code==='INVALID_ACTION'?400:409,code,'Copilotへの接続状態を確認してください。');
  }
}

async function handleApi(request, response, requestUrl) {
  if (requestUrl.pathname.startsWith('/api/copilot-worker/')) {
    const bridge=getCopilotService();
    if(request.method!=='POST'||!copilotSecureRequest(request)||!bridge.authorized(request)){apiError(response,403,'worker_required','Forbidden');return;}
    try {
      if(requestUrl.pathname==='/api/copilot-worker/poll'){sendJson(response,200,{job:await bridge.poll()});return;}
      if(requestUrl.pathname==='/api/copilot-worker/result'){bridge.complete(await readJson(request,4*1024*1024));sendJson(response,200,{ok:true});return;}
      apiError(response,404,'not_found','Not Found');
    }catch{apiError(response,400,'worker_request_failed','Invalid worker request');}
    return;
  }
  if (requestUrl.pathname.startsWith('/api/copilot/')) return handleCopilot(request,response,requestUrl);
  const segments = requestUrl.pathname.split("/").filter(Boolean);

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/moderation") {
    if (!requireAdmin(request, response)) return;
    const reason = requestUrl.searchParams.get("reasonCode");
    if (reason && !REMOVAL_REASONS.some(item => item.key === reason)) {
      apiError(response, 400, "invalid_reason", "Unknown reason category."); return;
    }
    sendJson(response, 200, moderationPayload(requestUrl.searchParams)); return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/feedback") {
    if (!requireAdmin(request, response)) return;
    const params = requestUrl.searchParams;
    const status = params.get("status") || "";
    const category = params.get("category") || "";
    if ((status && !FEEDBACK_STATUSES.has(status)) || (category && !FEEDBACK_CATEGORIES.has(category))) {
      apiError(response, 400, "invalid_filter", "Unknown feedback filter."); return;
    }
    const clauses = []; const args = [];
    if (status) { clauses.push("f.status=?"); args.push(status); }
    if (category) { clauses.push("f.category=?"); args.push(category); }
    const where = clauses.length ? ` WHERE ${clauses.join(" AND ")}` : "";
    const page = boundedInteger(params.get("page"), 1, 100000);
    const pageSize = boundedInteger(params.get("pageSize"), 20, 50);
    const items = db.prepare(`SELECT f.*,u.display_name FROM feedback f LEFT JOIN users u ON u.id=f.user_id
      ${where} ORDER BY f.created_at DESC,f.id DESC LIMIT ? OFFSET ?`).all(...args,pageSize,(page-1)*pageSize).map(feedbackPayload);
    const statusCounts = {new:0,in_review:0,resolved:0,dismissed:0};
    for (const row of db.prepare("SELECT status,COUNT(*) AS n FROM feedback GROUP BY status").all()) statusCounts[row.status] = Number(row.n);
    const weeks = boundedInteger(params.get("weeks"),12,52);
    const weekly = db.prepare(`SELECT date(created_at,'+9 hours',printf('-%d days',
      (CAST(strftime('%w',created_at,'+9 hours') AS INTEGER)+6)%7)) AS week_start,COUNT(*) AS n
      FROM feedback WHERE created_at >= datetime('now',?) GROUP BY week_start ORDER BY week_start DESC`)
      .all(`-${weeks*7} days`).map(row=>({weekStart:row.week_start,count:Number(row.n)}));
    sendJson(response, 200, {items,total:Number(db.prepare(`SELECT COUNT(*) AS n FROM feedback f${where}`).get(...args).n),page,pageSize,statusCounts,weekly}); return;
  }

  if (request.method === "PUT" && segments.length === 4 && segments.slice(0,3).join("/") === "api/admin/feedback") {
    const admin = requireAdmin(request, response); if (!admin) return;
    const id = Number(segments[3]); const body = await readJson(request);
    const note = String(body.adminNote || "").trim();
    if (!Number.isSafeInteger(id) || id < 1 || !FEEDBACK_STATUSES.has(body.status) || note.length > 2000) {
      apiError(response, 400, "invalid_feedback_update", "Invalid feedback status or note."); return;
    }
    if (!db.prepare("SELECT id FROM feedback WHERE id=?").get(id)) { apiError(response,404,"feedback_not_found","Feedback not found."); return; }
    withTransaction(() => {
      db.prepare("UPDATE feedback SET status=?,admin_note=?,updated_at=CURRENT_TIMESTAMP,updated_by=? WHERE id=?").run(body.status,note,admin.id,id);
      db.prepare("INSERT INTO feedback_events(feedback_id,status,admin_note,actor_user_id,source) VALUES (?,?,?,?,?)").run(id,body.status,note,admin.id,"admin");
    });
    sendJson(response,200,{feedback:feedbackPayload(db.prepare("SELECT * FROM feedback WHERE id=?").get(id))}); return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/selection-policies") {
    if (!requireAdmin(request,response)) return;
    sendJson(response,200,selectionPoliciesPayload()); return;
  }

  if (request.method === "PUT" && segments.length === 4 && segments.slice(0,3).join("/") === "api/admin/selection-policies") {
    const admin = requireAdmin(request,response); if (!admin) return;
    const key = decodeURIComponent(segments[3]); const body = await readJson(request);
    const note = String(body.adminNote || "").trim();
    if (!POLICY_PRESETS.some(item => item.key === key) || typeof body.enabled !== "boolean" ||
        !["approved","pending"].includes(body.reviewStatus) || note.length > 2000 || (body.enabled && body.reviewStatus !== "approved")) {
      apiError(response,400,"invalid_policy","Choose an approved preset before enabling it."); return;
    }
    withTransaction(() => {
      db.prepare(`UPDATE selection_policy_approvals SET enabled=?,review_status=?,admin_note=?,
        updated_at=CURRENT_TIMESTAMP,source='admin',approved_by=? WHERE policy_key=?`)
        .run(body.enabled?1:0,body.reviewStatus,note,admin.id,key);
      db.prepare(`INSERT INTO selection_policy_events(edition,policy_key,enabled,review_status,admin_note,actor_user_id,source,version)
        VALUES (?,?,?,?,?,?,'admin',1)`).run(EDITION,key,body.enabled?1:0,body.reviewStatus,note,admin.id);
    });
    sendJson(response,200,selectionPoliciesPayload()); return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/config") {
    sendJson(response, 200, PUBLIC_CONFIG);
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/status") {
    sendJson(response, 200, {
      status: "ok",
      storage: "sqlite",
      time: new Date().toISOString(),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/auth/me") {
    const user = authenticatedUser(request);
    sendJson(response, 200, {
      authenticated: Boolean(user),
      user,
    });
    return;
  }

  if (!assertSameOrigin(request, response)) return;

  if (request.method === "POST" && requestUrl.pathname === "/api/auth/register") {
    if (authRateLimited(request, "register")) {
      apiError(response, 429, "too_many_attempts", "Please wait before trying again.");
      return;
    }
    const body = await readJson(request);
    const email = normalizeEmail(body.email);
    const displayName = String(body.displayName || "").trim();
    const password = String(body.password || "");
    const favorites = Array.isArray(body.favorites) ? body.favorites.slice(0, 5000) : [];
    if (!validEmail(email) || !validDisplayName(displayName) || !validPassword(password)) {
      apiError(response, 400, "invalid_registration", "Invalid registration details.");
      return;
    }
    if (sharedIdentity ? sharedIdentity.byEmail(email) : statements.userByEmail.get(email)) {
      apiError(response, 409, "email_in_use", "This email address is already registered.");
      return;
    }
    if (sharedIdentity && body.subscriptions !== undefined && !validSubscriptionChoices(body.subscriptions)) {
      apiError(response, 400, "invalid_subscription", "Both subscription choices must be boolean.");
      return;
    }
    const passwordData = hashPassword(password);
    let user;
    try {
      if (sharedIdentity) {
        const choices = body.subscriptions || (typeof body.mailSubscribed === "boolean" ? { [EDITION]: body.mailSubscribed } : {});
        const identity = sharedIdentity.register({ email, displayName, ...passwordData, isAdmin: ADMIN_EMAILS.has(email), choices });
        user = publicUser(sharedIdentity.localUser(identity));
      } else {
        const userId = Number(statements.insertUser.run(email, displayName, passwordData.hash, passwordData.salt).lastInsertRowid);
        if (ADMIN_EMAILS.has(email)) statements.markAdmin.run(email);
        statements.subscribeRegisteredUser.run(email, displayName, userId, IS_EXTERIOR ? 0 : 1);
        if (typeof body.mailSubscribed === "boolean") {
          const subscription = statements.mailingSubscriptionByEmail.get(email);
          statements.setMailSubscriptionEnabled.run(body.mailSubscribed ? 1 : 0, subscription.id);
        }
        user = publicUser(statements.userById.get(userId));
      }
    } catch (error) {
      if (String(error.message).includes("UNIQUE")) {
        apiError(response, 409, "email_in_use", "This email address is already registered.");
        return;
      }
      throw error;
    }
    claimClientActivity(user, body.clientId, favorites);
    createSession(user.identityId || user.id, request, response);
    sendJson(response, 201, { authenticated: true, user });
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/auth/login") {
    if (authRateLimited(request, "login")) {
      apiError(response, 429, "too_many_attempts", "Please wait before trying again.");
      return;
    }
    const body = await readJson(request);
    const email = normalizeEmail(body.email);
    const password = String(body.password || "");
    const row = sharedIdentity ? sharedIdentity.byEmail(email) : statements.userByEmail.get(email);
    if (!row || !verifyPassword(password, row.password_salt, row.password_hash)) {
      apiError(response, 401, "invalid_credentials", "Email address or password is incorrect.");
      return;
    }
    const user = publicUser(sharedIdentity ? sharedIdentity.localUser(row) : row);
    const favorites = Array.isArray(body.favorites) ? body.favorites.slice(0, 5000) : [];
    claimClientActivity(user, body.clientId, favorites);
    createSession(user.identityId || user.id, request, response);
    sendJson(response, 200, { authenticated: true, user });
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/auth/logout") {
    authenticatedUser(request);
    if (request.authTokenHash) {
      if (sharedIdentity) sharedIdentity.deleteSession(request.authTokenHash);
      else statements.deleteSession.run(request.authTokenHash);
    }
    response.setHeader("Set-Cookie", sessionCookie("", request, 0));
    sendJson(response, 200, { authenticated: false, user: null });
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/auth/claim") {
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    const favorites = Array.isArray(body.favorites) ? body.favorites.slice(0, 5000) : [];
    claimClientActivity(user, body.clientId, favorites);
    sendJson(response, 200, { authenticated: true, user });
    return;
  }

  if (request.method === "PUT" && requestUrl.pathname === "/api/auth/profile") {
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    const displayName = String(body.displayName || "").trim();
    if (!validDisplayName(displayName)) {
      apiError(response, 400, "invalid_display_name", "Invalid display name.");
      return;
    }
    if (sharedIdentity) sharedIdentity.profile(user.identityId, displayName);
    else withTransaction(() => {
      statements.updateUserName.run(displayName, user.id);
      statements.updateCommentNames.run(displayName, user.id);
    });
    sendJson(response, 200, {
      authenticated: true,
      user: publicUser(statements.userById.get(user.id)),
    });
    return;
  }

  if (sharedIdentity && request.method === "PUT" && requestUrl.pathname === "/api/auth/password") {
    const user = requireUser(request, response);
    if (!user) return;
    if (authRateLimited(request, "password")) {
      apiError(response, 429, "too_many_attempts", "Please wait before trying again.");
      return;
    }
    const body = await readJson(request);
    const identity = sharedIdentity.byId(user.identityId);
    if (!validPassword(body.currentPassword) || !verifyPassword(body.currentPassword, identity.password_salt, identity.password_hash)) {
      apiError(response, 401, "invalid_current_password", "Current password is incorrect.");
      return;
    }
    if (!validPassword(body.newPassword)) {
      apiError(response, 400, "invalid_password", "Password must be between 8 and 128 characters.");
      return;
    }
    const next = hashPassword(body.newPassword);
    sharedIdentity.changePassword(user.identityId, next.hash, next.salt);
    createSession(user.identityId, request, response);
    sendJson(response, 200, { authenticated: true, user });
    return;
  }

  if (sharedIdentity && ["GET", "PUT"].includes(request.method) && requestUrl.pathname === "/api/me/subscriptions") {
    const user = requireUser(request, response);
    if (!user) return;
    if (request.method === "PUT") {
      const body = await readJson(request);
      if (!validSubscriptionChoices(body.subscriptions)) {
        apiError(response, 400, "invalid_subscription", "Both subscription choices must be boolean.");
        return;
      }
      if (body.expectedSubscriptions !== undefined && !validSubscriptionChoices(body.expectedSubscriptions)) {
        apiError(response, 400, "invalid_subscription", "Both expected subscription choices must be boolean.");
        return;
      }
      try {
        sharedIdentity.setSubscriptions(user.identityId, body.subscriptions, body.expectedSubscriptions);
      } catch (error) {
        if (error.code === "subscription_conflict") {
          apiError(response, 409, error.code, error.message);
          return;
        }
        throw error;
      }
    }
    sendJson(response, 200, { subscriptions: sharedIdentity.subscriptions(user.email) });
    return;
  }

  if (["GET", "PUT"].includes(request.method) && requestUrl.pathname === "/api/me/subscription") {
    const user = requireUser(request, response);
    if (!user) return;
    if (request.method === "PUT") {
      const body = await readJson(request);
      if (typeof body.enabled !== "boolean") {
        apiError(response, 400, "invalid_subscription", "enabled must be a boolean.");
        return;
      }
      if (sharedIdentity) sharedIdentity.setSubscriptions(user.identityId, { [EDITION]: body.enabled });
      else {
        statements.subscribeRegisteredUser.run(user.email, user.displayName, user.id, 0);
        const subscription = statements.mailingSubscriptionByEmail.get(user.email);
        statements.setMailSubscriptionEnabled.run(body.enabled ? 1 : 0, subscription.id);
      }
    }
    sendJson(response, 200, {
      edition: EDITION,
      enabled: Boolean(statements.mailingSubscriptionByEmail.get(user.email)?.enabled),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/users/mentions") {
    const user = requireUser(request, response);
    if (!user) return;
    sendJson(response, 200, {
      users: statements.mentionableUsers
        .all()
        .filter((row) => Number(row.id) !== user.id)
        .map((row) => ({ displayName: row.display_name })),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/interactions") {
    sendJson(response, 200, {
      interactions: allInteractions(authenticatedUser(request)),
    });
    return;
  }

  if (
    request.method === "GET" &&
    segments.length === 3 &&
    segments[0] === "api" &&
    segments[1] === "interactions"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_item_id", "Invalid item ID.");
      return;
    }
    sendJson(
      response,
      200,
      interactionFor(
        itemId,
        requestUrl.searchParams.get("clientId"),
        true,
        authenticatedUser(request),
      ),
    );
    return;
  }

  if (["GET", "PUT"].includes(request.method) && requestUrl.pathname === "/api/me/release-history") {
    const user = requireUser(request, response);
    if (!user) return;
    const userId = user.identityId || user.id;
    if (request.method === "PUT") {
      const body = await readJson(request);
      // An old tab must not mark notices read for a newly signed-in person.
      if (body.userId !== userId) {
        apiError(response, 409, "account_changed", "The signed-in account changed. Reload before saving.");
        return;
      }
      if (!Array.isArray(body.seen) || body.seen.length > 200 || body.seen.some(key =>
        typeof key !== "string" || !/^rh1:\d{4}-\d{2}-\d{2}:[a-f0-9]{16}$/.test(key))) {
        apiError(response, 400, "invalid_release_history", "Invalid release history entries.");
        return;
      }
      releaseHistory.mark(userId, [...new Set(body.seen)]);
    }
    sendJson(response, 200, { userId, seen: releaseHistory.get(userId) });
    return;
  }

  // Explicit page activity only: shared auth checks and admin report reads do not
  // establish use of this edition. IDs always belong to this edition's local DB.
  if (request.method === "POST" && requestUrl.pathname === "/api/me/usage") {
    const user = requireUser(request, response);
    if (!user) return;
    statements.recordUserUsage.run(user.id, jstDateKey());
    sendJson(response, 200, { edition: EDITION, recorded: true });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/access") {
    sendJson(response, 200, accessStats());
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/access") {
    const body = await readJson(request);
    if (!validClientId(body.clientId)) {
      apiError(response, 400, "invalid_client_id", "Invalid client ID.");
      return;
    }
    const dateKey = jstDateKey();
    withTransaction(() => {
      const inserted = statements.insertAccessClient.run(body.clientId, dateKey);
      if (Number(inserted.changes) === 1) {
        statements.incrementAccessDay.run(dateKey);
        statements.incrementAccessTotal.run();
      }
    });
    sendJson(response, 200, accessStats());
    return;
  }

  if (
    request.method === "POST" &&
    requestUrl.pathname === "/api/access/reset-today"
  ) {
    if (!requireAdmin(request, response)) return;
    const dateKey = jstDateKey();
    withTransaction(() => {
      const previous = Number(
        statements.todayAccess.get(dateKey)?.visit_count || 0,
      );
      statements.resetAccessDay.run(dateKey);
      statements.deleteAccessClients.run(dateKey);
      statements.changeAccessTotal.run(previous);
    });
    sendJson(response, 200, accessStats());
    return;
  }

  if (
    request.method === "PUT" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "irrelevant"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const body = await readJson(request);
    const user = requireUser(request, response);
    if (!user) return;
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_request", "Invalid item ID.");
      return;
    }
    const markedIrrelevant = Boolean(body.markedIrrelevant);
    withTransaction(() => {
      statements.ensureInteraction.run(itemId);
      if (markedIrrelevant) {
        statements.insertUserIrrelevant.run(itemId, user.id);
      } else {
        statements.deleteUserIrrelevant.run(itemId, user.id);
      }
    });
    sendJson(response, 200, interactionFor(itemId, body.clientId, true, user));
    return;
  }

  if (
    request.method === "PUT" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "hidden"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    const reason = String(body.reason || "").trim();
    const reasonCode = body.reasonCode || classifyLegacyRemoval(reason);
    const itemKind = body.itemKind || itemKindFor(itemId);
    const sourceUrl = String(body.sourceUrl || "").trim();
    if (!validItemId(itemId) || reason.length < 2 || reason.length > 500 ||
        !REMOVAL_REASONS.some(item => item.key === reasonCode) || !["news","idea"].includes(itemKind) ||
        (body.edition && body.edition !== EDITION) || (sourceUrl && !validImageUrl(sourceUrl))) {
      apiError(response, 400, "invalid_removal", "A removal reason between 2 and 500 characters is required.");
      return;
    }
    withTransaction(() => {
      const previous = statements.hiddenItem.get(itemId);
      const nextSourceUrl = sourceUrl || previous?.source_url || "";
      if (previous && previous.reason === reason && previous.reason_code === reasonCode &&
          previous.item_kind === itemKind && previous.source_url === nextSourceUrl) return;
      statements.ensureInteraction.run(itemId);
      statements.hideItem.run(itemId, reason, user.id, reasonCode, itemKind, EDITION, nextSourceUrl);
      const current = statements.hiddenItem.get(itemId);
      if (!previous || ["reason","reason_code","item_kind","source_url"].some(key => previous[key] !== current[key])) {
        appendModerationEvent(current, previous ? "reason_changed" : "hide", user.id);
      }
    });
    sendJson(response, 200, interactionFor(itemId, body.clientId, true, user));
    return;
  }

  if (
    request.method === "PUT" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "like"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const body = await readJson(request);
    const user = requireUser(request, response);
    if (!user) return;
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_request", "Invalid item ID.");
      return;
    }
    const liked = Boolean(body.liked);
    withTransaction(() => {
      statements.ensureInteraction.run(itemId);
      const current = Boolean(statements.hasUserLike.get(itemId, user.id));
      if (liked && !current) {
        statements.insertUserLike.run(itemId, user.id);
        statements.changeLikes.run(1, itemId);
      } else if (!liked && current) {
        statements.deleteUserLike.run(itemId, user.id);
        statements.changeLikes.run(-1, itemId);
      }
    });
    sendJson(response, 200, interactionFor(itemId, body.clientId, true, user));
    return;
  }

  if (
    request.method === "POST" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "comments"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const body = await readJson(request);
    const text = String(body.text || "").trim();
    const user = requireUser(request, response);
    if (!user) return;
    if (body.copilotAnswerVisibility !== undefined &&
        (body.copilotAnswerVisibility !== 'public' ||
         !require('./copilot-comment-answers').mention(text) || !/^(jp|us|eu|cn|in|paper)\d+$/.test(itemId))) {
      apiError(response,400,'invalid_copilot_visibility','公開回答は記事への@Copilot質問で指定してください。');return;
    }
    if (
      !validItemId(itemId) ||
      !text ||
      text.length > 500
    ) {
      apiError(response, 400, "invalid_comment", "Invalid comment.");
      return;
    }
    const parentCommentId = body.parentCommentId == null
      ? null
      : Number(body.parentCommentId);
    const parentComment = parentCommentId == null
      ? null
      : statements.findComment.get(parentCommentId, itemId);
    if (parentCommentId != null && (
      !Number.isSafeInteger(parentCommentId) || !parentComment
    )) {
      apiError(response, 400, "invalid_parent_comment", "Reply target was not found.");
      return;
    }
    let createdCommentId;
    withTransaction(() => {
      statements.ensureInteraction.run(itemId);
      const inserted = statements.insertComment.run(
        itemId,
        user.displayName,
        text,
        validClientId(body.clientId) ? body.clientId : null,
        user.id,
        parentCommentId,
      );
      createdCommentId = Number(inserted.lastInsertRowid);
      if(body.copilotAnswerVisibility==='public')publicCopilotAnswers.consent(user,itemId,createdCommentId);
      notifyCommentParticipants(
        itemId,
        Number(inserted.lastInsertRowid),
        user,
        parentComment,
        mentionedUserIds(text, user.id),
      );
    });
    sendJson(response, 201, {...interactionFor(itemId, body.clientId, true, user), createdCommentId});
    return;
  }

  if (
    request.method === "DELETE" &&
    segments.length === 5 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "comments"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const commentId = Number(segments[4]);
    const clientId = requestUrl.searchParams.get("clientId");
    const user = IS_EXTERIOR ? requireUser(request, response) : authenticatedUser(request);
    if (IS_EXTERIOR && !user) return;
    if (
      !validItemId(itemId) ||
      !Number.isSafeInteger(commentId) ||
      (!user && !validClientId(clientId))
    ) {
      apiError(response, 400, "invalid_request", "Invalid delete request.");
      return;
    }
    const comment = statements.findComment.get(commentId, itemId);
    if (!comment) {
      apiError(response, 404, "comment_not_found", "Comment was not found.");
      return;
    }
    const ownsComment = user
      ? Number(comment.user_id) === user.id
      : !comment.user_id && (!comment.client_id || comment.client_id === clientId);
    if (!ownsComment) {
      apiError(response, 403, "comment_owner_required", "Only the author can delete this comment.");
      return;
    }
    withTransaction(() => {
      statements.detachCommentReplies.run(commentId);
      statements.deleteComment.run(commentId, itemId);
    });
    sendJson(response, 200, interactionFor(itemId, clientId, true, user));
    return;
  }

  if (
    request.method === "PUT" &&
    segments.length === 6 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "comments" &&
    segments[5] === "like"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const commentId = Number(segments[4]);
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    if (!validItemId(itemId) || !Number.isSafeInteger(commentId)) {
      apiError(response, 400, "invalid_request", "Invalid comment like request.");
      return;
    }
    const comment = statements.findComment.get(commentId, itemId);
    if (!comment) {
      apiError(response, 404, "comment_not_found", "Comment was not found.");
      return;
    }
    withTransaction(() => {
      if (Boolean(body.liked)) {
        const inserted = statements.insertCommentLike.run(commentId, user.id);
        if (Number(inserted.changes) === 1 && comment.user_id && Number(comment.user_id) !== user.id) {
          statements.insertNotification.run(
            Number(comment.user_id),
            user.id,
            "comment_like",
            itemId,
            commentId,
          );
        }
      } else {
        statements.deleteCommentLike.run(commentId, user.id);
        statements.deleteCommentLikeNotification.run(commentId, user.id);
      }
    });
    sendJson(
      response,
      200,
      interactionFor(itemId, body.clientId, true, user),
    );
    return;
  }

  if (
    (request.method === "PUT" || request.method === "DELETE") &&
    segments.length === 3 &&
    segments[0] === "api" &&
    segments[1] === "favorites"
  ) {
    const user = requireUser(request, response);
    if (!user) return;
    const itemId = decodeURIComponent(segments[2]);
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_item_id", "Invalid favorite item ID.");
      return;
    }
    if (request.method === "PUT") statements.insertFavorite.run(itemId, user.id);
    else statements.deleteFavorite.run(itemId, user.id);
    sendJson(response, 200, {
      favorites: statements.userFavorites.all(user.id).map((row) => row.item_id),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/me/activity") {
    const user = requireUser(request, response);
    if (!user) return;
    const notifications = notificationPayload(user.id, 100);
    sendJson(response, 200, {
      user,
      favorites: statements.userFavorites.all(user.id).map((row) => row.item_id),
      likes: statements.userLikes.all(user.id).map((row) => row.item_id),
      irrelevant: statements.userIrrelevant.all(user.id).map((row) => row.item_id),
      comments: statements.userComments.all(user.id).map((row) => ({
        id: Number(row.id),
        itemId: row.item_id,
        text: row.comment_text,
        createdAt: row.created_at,
      })),
      participated: statements.userParticipation
        .all(user.id, user.id, user.id)
        .map((row) => ({
          itemId: row.item_id,
          activityAt: row.activity_at,
        })),
      notifications: notifications.notifications,
      unreadNotifications: notifications.unreadCount,
      feedback: statements.userFeedback.all(user.id).map(feedbackPayload),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/activity/recent") {
    if (!PUBLIC_CONFIG.allowGuestRead && !requireUser(request, response)) return;
    const limit = Math.max(
      1,
      Math.min(12, Number(requestUrl.searchParams.get("limit")) || 6),
    );
    sendJson(response, 200, {
      activity: statements.recentActivity.all(limit).map((row) => ({
        commentId: Number(row.id),
        itemId: row.item_id,
        user: row.display_name,
        text: row.comment_text,
        type: row.parent_comment_id ? "comment_reply" : "article_comment",
        createdAt: row.created_at,
        comments: Number(row.comment_count || 0),
        likes: Number(row.like_count || 0),
      })),
    });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/notifications") {
    const user = requireUser(request, response);
    if (!user) return;
    sendJson(
      response,
      200,
      notificationPayload(user.id, requestUrl.searchParams.get("limit")),
    );
    return;
  }

  if (request.method === "PUT" && requestUrl.pathname === "/api/notifications/read") {
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    if (body.all) {
      statements.markAllNotificationsRead.run(user.id);
    } else {
      const ids = Array.isArray(body.ids)
        ? [...new Set(body.ids.map(Number).filter(Number.isSafeInteger))].slice(0, 100)
        : [];
      for (const id of ids) statements.markNotificationRead.run(id, user.id);
    }
    sendJson(response, 200, notificationPayload(user.id, 30));
    return;
  }

  if (
    (request.method === "PUT" || request.method === "DELETE") &&
    segments[0] === "api" && (
      (segments.length === 4 && segments[1] === "items" && segments[3] === "image") ||
      (segments.length === 5 && segments[1] === "admin" && segments[2] === "items" && segments[4] === "image")
    )
  ) {
    // Retain the old administrator URL for cached clients. The member URL
    // grants only article-image edits, with the same URL validation and author ID.
    const legacy = segments[1] === "admin";
    const user = legacy ? requireAdmin(request, response) : requireUser(request, response);
    if (!user) return;
    const itemId = decodeURIComponent(segments[legacy ? 3 : 2]);
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_item_id", "Invalid item ID.");
      return;
    }
    statements.ensureInteraction.run(itemId);
    if (request.method === "DELETE") {
      statements.deleteItemImageOverride.run(itemId);
      sendJson(response, 200, interactionFor(itemId, "", true, user));
      return;
    }
    const body = await readJson(request);
    const urls = body.imageUrls === undefined ? [body.imageUrl] : body.imageUrls;
    if (!Array.isArray(urls) || urls.length < 1 || urls.length > 5 ||
        urls.some(url => typeof url !== "string" || !validImageUrl(url.trim()))) {
      apiError(response, 400, "invalid_image_url", "Specify 1 to 5 HTTP or HTTPS image URLs.");
      return;
    }
    const imageUrls = [...new Set(urls.map(url => new URL(url.trim()).href))];
    statements.upsertItemImageOverride.run(itemId, imageUrls[0], user.id, JSON.stringify(imageUrls));
    sendJson(response, 200, interactionFor(itemId, "", true, user));
    return;
  }

  if (!IS_EXTERIOR && request.method === "GET" && requestUrl.pathname === "/api/idea-report-methods") {
    if (!requireUser(request, response)) return;
    const release = activeRelease();
    const file = release && path.join(DATA_DIR, "idea-report-methods", release.releaseId + ".json");
    const methods = file && fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf8")) : {};
    sendJson(response, 200, methods, {"Cache-Control":"private, no-store"});
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/weekly-reports") {
    if (!requireAdmin(request, response)) return;
    const reportFile = path.join(DATA_DIR, "weekly-reports.json");
    const reports = fs.existsSync(reportFile) ? JSON.parse(fs.readFileSync(reportFile, "utf8").replace(/^\uFEFF/, "")) : {reports: []};
    sendJson(response, 200, reports);
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/overview") {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    const users = statements.adminUsers.all().map((row) => ({
      id: Number(row.id),
      email: row.email,
      displayName: row.display_name,
      isAdmin: Boolean(row.is_admin),
      createdAt: row.created_at,
      updatedAt: row.updated_at,
      lastSeenAt: row.last_seen_at,
      usageDays: Number(row.usage_days || 0),
      favorites: Number(row.favorites || 0),
      likes: Number(row.likes || 0),
      irrelevant: Number(row.irrelevant || 0),
      comments: Number(row.comments || 0),
      feedback: Number(row.feedback || 0),
    }));
    const feedback = statements.adminFeedback.all().map((row) => ({
      id: Number(row.id),
      category: row.category,
      message: row.message,
      itemId: row.item_id,
      pageUrl: row.page_url,
      status: row.status,
      createdAt: row.created_at,
      displayName: row.display_name,
      email: row.email,
    }));
    const hiddenItems = statements.adminHiddenItems.all().map((row) => ({
      itemId: row.item_id,
      reason: row.reason,
      createdAt: row.created_at,
      updatedAt: row.updated_at,
      createdByName: row.created_by_name,
      createdByEmail: row.created_by_email,
    }));
    sendJson(response, 200, {
      edition: { id: EDITION, name: PUBLIC_CONFIG.name },
      usage: editionUsageStats(),
      totals: {
        users: users.length,
        activeUsers: users.filter((user) => user.lastSeenAt).length,
        favorites: users.reduce((sum, user) => sum + user.favorites, 0),
        likes: users.reduce((sum, user) => sum + user.likes, 0),
        irrelevant: users.reduce((sum, user) => sum + user.irrelevant, 0),
        comments: users.reduce((sum, user) => sum + user.comments, 0),
        feedback: users.reduce((sum, user) => sum + user.feedback, 0),
        mailRecipients: mailingListPayload().activeCount,
        hiddenItems: Number(db.prepare("SELECT COUNT(*) AS n FROM hidden_items").get().n),
      },
      users,
      feedback,
      mailingList: mailingListPayload().recipients,
      hiddenItems,
    });
    return;
  }

  if (
    request.method === "DELETE" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "admin" &&
    segments[2] === "hidden-items"
  ) {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    const itemId = decodeURIComponent(segments[3]);
    if (!validItemId(itemId)) {
      apiError(response, 400, "invalid_item_id", "Invalid item ID.");
      return;
    }
    const hidden = statements.hiddenItem.get(itemId);
    if (!hidden) {
      apiError(response, 404, "hidden_item_not_found", "Removed item was not found.");
      return;
    }
    withTransaction(() => {
      appendModerationEvent(hidden, "restore", admin.id);
      statements.restoreHiddenItem.run(itemId);
    });
    sendJson(response, 200, { restored: true, itemId });
    return;
  }

  if (request.method === "GET" && requestUrl.pathname === "/api/admin/mailing-list") {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    sendJson(response, 200, mailingListPayload());
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/admin/mailing-list") {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    const body = await readJson(request);
    const email = normalizeEmail(body.email);
    const displayName = String(body.displayName || "").trim();
    if (!validEmail(email) || (displayName && !validDisplayName(displayName))) {
      apiError(response, 400, "invalid_recipient", "Invalid recipient details.");
      return;
    }
    if (statements.mailingSubscriptionByEmail.get(email)) {
      apiError(response, 409, "recipient_exists", "This email address is already registered.");
      return;
    }
    statements.insertManualMailSubscription.run(email, displayName || null);
    sendJson(response, 201, mailingListPayload());
    return;
  }

  if (
    request.method === "PUT" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "admin" &&
    segments[2] === "mailing-list"
  ) {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    const id = Number(segments[3]);
    const body = await readJson(request);
    if (!Number.isSafeInteger(id) || id < 1 || typeof body.enabled !== "boolean") {
      apiError(response, 400, "invalid_recipient", "Invalid recipient update.");
      return;
    }
    const result = statements.setMailSubscriptionEnabled.run(body.enabled ? 1 : 0, id);
    if (!result.changes) {
      apiError(response, 404, "recipient_not_found", "Recipient was not found.");
      return;
    }
    sendJson(response, 200, mailingListPayload());
    return;
  }

  if (
    request.method === "DELETE" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "admin" &&
    segments[2] === "mailing-list"
  ) {
    const admin = requireAdmin(request, response);
    if (!admin) return;
    const id = Number(segments[3]);
    if (!Number.isSafeInteger(id) || id < 1) {
      apiError(response, 400, "invalid_recipient", "Invalid recipient ID.");
      return;
    }
    const result = statements.deleteManualMailSubscription.run(id);
    if (!result.changes) {
      apiError(response, 400, "recipient_not_deletable", "Registered users can only be disabled.");
      return;
    }
    sendJson(response, 200, mailingListPayload());
    return;
  }

  if (request.method === "POST" && requestUrl.pathname === "/api/feedback") {
    const user = requireUser(request, response);
    if (!user) return;
    const body = await readJson(request);
    const category = String(body.category || "other");
    const message = String(body.message || "").trim();
    const itemId = validItemId(body.itemId) ? body.itemId : null;
    const itemKind = itemId ? (body.itemKind || itemKindFor(itemId)) : null;
    const pageUrl = String(body.pageUrl || "").slice(0, 500) || null;
    if (!FEEDBACK_CATEGORIES.has(category) || !message || message.length > 2000 ||
        (body.itemId && !itemId) || (itemKind && !["news","idea"].includes(itemKind)) ||
        (body.edition && body.edition !== EDITION)) {
      apiError(response, 400, "invalid_feedback", "Invalid feedback.");
      return;
    }
    const result = statements.insertFeedback.run(
      user.id,
      category,
      message,
      itemId,
      pageUrl,
      itemKind,
      EDITION,
    );
    sendJson(response, 201, { id: Number(result.lastInsertRowid), status: "new" });
    return;
  }

  if (
    request.method === "POST" &&
    segments.length === 4 &&
    segments[0] === "api" &&
    segments[1] === "interactions" &&
    segments[3] === "read"
  ) {
    const itemId = decodeURIComponent(segments[2]);
    const body = await readJson(request);
    if (!validItemId(itemId) || !validClientId(body.clientId)) {
      apiError(response, 400, "invalid_request", "Invalid item or client ID.");
      return;
    }
    const readingUser = authenticatedUser(request);
    withTransaction(() => {
      statements.ensureInteraction.run(itemId);
      if (readingUser) recordUserArticleRead.run(readingUser.id, itemId, jstDateKey());
      const inserted = statements.insertRead.run(
        itemId,
        body.clientId,
        jstDateKey(),
      );
      if (Number(inserted.changes) === 1) {
        statements.incrementReads.run(itemId);
      }
    });
    sendJson(
      response,
      200,
      interactionFor(itemId, body.clientId, false, authenticatedUser(request)),
    );
    return;
  }

  apiError(response, 404, "api_not_found", "API endpoint was not found.");
}

const gzipAsync = promisify(gzip);
const compressedAssets = new Map();
const pendingAssets = new Map();
const ASSET_CACHE_LIMIT = 32 * 1024 * 1024;
let assetCacheBytes = 0;

function acceptsGzip(value = "") {
  const encodings = new Map(String(value).split(",").map(part => {
    const [name, ...parameters] = part.trim().toLowerCase().split(";");
    const quality = parameters.find(parameter => /^\s*q\s*=/.test(parameter));
    return [name, quality ? Number(quality.split("=")[1]) : 1];
  }));
  return (encodings.get("gzip") ?? encodings.get("*") ?? 0) > 0;
}

async function compressedAsset(filePath, key) {
  if (compressedAssets.has(key)) {
    const value = compressedAssets.get(key);
    compressedAssets.delete(key);
    compressedAssets.set(key, value);
    return value;
  }
  if (pendingAssets.has(key)) return pendingAssets.get(key);
  const pending = (async () => {
    const value = await gzipAsync(await fs.promises.readFile(filePath), { level: 6 });
    while (assetCacheBytes + value.length > ASSET_CACHE_LIMIT && compressedAssets.size) {
      const oldest = compressedAssets.keys().next().value;
      assetCacheBytes -= compressedAssets.get(oldest).length;
      compressedAssets.delete(oldest);
    }
    if (value.length <= ASSET_CACHE_LIMIT) {
      compressedAssets.set(key, value);
      assetCacheBytes += value.length;
    }
    return value;
  })();
  pendingAssets.set(key, pending);
  try { return await pending; } finally { pendingAssets.delete(key); }
}

async function serveFile(request, response, releaseDir, pathname) {
  let decodedPath;
  try {
    decodedPath = decodeURIComponent(pathname);
  } catch (_) {
    send(response, 400, "Bad Request", "text/plain; charset=utf-8");
    return;
  }

  const relativePath =
    decodedPath === "/" ? "index.html" : decodedPath.replace(/^\/+/, "");
  const filePath = path.resolve(releaseDir, relativePath);
  const releasePrefix = `${path.resolve(releaseDir)}${path.sep}`;

  if (!filePath.startsWith(releasePrefix)) {
    send(response, 403, "Forbidden", "text/plain; charset=utf-8");
    return;
  }

  const normalizedPath = path.relative(releaseDir, filePath).replace(/\\/g, "/").toLowerCase();
  const protectedContent = ["news_data.js", "policy_data.js", "policy_highlights.js", "insights_data.js"].includes(normalizedPath)
    || normalizedPath.startsWith("images/");
  // Authorize the resolved path before checking ETags, including encoded URLs.
  if (protectedContent && !PUBLIC_CONFIG.allowGuestRead && !authenticatedUser(request)) {
    send(response, 401, "Login is required to access DailyNews content.", "text/plain; charset=utf-8",
      { "Cache-Control": "no-store" });
    return;
  }

  let stat;
  try {
    stat = fs.lstatSync(filePath);
  } catch (_) {
    send(response, 404, "Not Found", "text/plain; charset=utf-8");
    return;
  }

  if (!stat.isFile() || stat.isSymbolicLink()) {
    send(response, 404, "Not Found", "text/plain; charset=utf-8");
    return;
  }

  const extension = path.extname(filePath).toLowerCase();
  const contentType = MIME_TYPES.get(extension);
  if (!contentType) {
    send(response, 403, "Forbidden", "text/plain; charset=utf-8");
    return;
  }

  // Releases have immutable paths. Revalidate changing URLs on every visit so
  // publication becomes visible immediately while unchanged bodies are reused.
  const key = `${filePath}:${stat.size}:${stat.mtimeMs}:${stat.ctimeMs}`;
  const etag = `W/"${crypto.createHash("sha256").update(key).digest("hex").slice(0, 32)}"`;
  const compressible = /\.(html|js|json|css|svg|txt|xml)$/.test(extension)
    && stat.size >= 1024 && stat.size <= ASSET_CACHE_LIMIT;
  const headers = {
    "Content-Type": contentType,
    "Cache-Control": "private, no-cache",
    ETag: etag,
    ...(compressible ? { Vary: "Accept-Encoding" } : {}),
    ...commonHeaders(),
  };
  const matches = String(request.headers["if-none-match"] || "").split(",")
    .some(value => value.trim() === "*" || value.trim().replace(/^W\//, "") === etag.slice(2));
  if (matches) {
    response.writeHead(304, headers);
    response.end();
    return;
  }
  const compressed = compressible && acceptsGzip(request.headers["accept-encoding"])
    ? await compressedAsset(filePath, key) : null;
  if (compressed) headers["Content-Encoding"] = "gzip";
  headers["Content-Length"] = compressed ? compressed.length : stat.size;
  response.writeHead(200, headers);

  if (request.method === "HEAD") {
    response.end();
    return;
  }

  if (compressed) {
    response.end(compressed);
    return;
  }

  const stream = fs.createReadStream(filePath);
  stream.on("error", (error) => {
    log(`Read error for ${relativePath}: ${error.message}`);
    response.destroy(error);
  });
  stream.pipe(response);
}

const server = http.createServer(async (request, response) => {
  const client = clientAddress(request);
  if (!isAllowedClient(client)) {
    log(`Rejected client ${client}`);
    send(
      response,
      403,
      "Access is limited to approved clients.",
      "text/plain; charset=utf-8",
    );
    return;
  }

  const requestUrl = new URL(
    request.url,
    `http://${request.headers.host || "localhost"}`,
  );
  if (BASE_PATH && requestUrl.pathname === BASE_PATH) {
    send(response, 308, "", "text/plain; charset=utf-8", { Location: `${BASE_PATH}/${requestUrl.search}` });
    return;
  }
  // IIS may preserve or strip the application prefix; support either upstream form.
  if (BASE_PATH && requestUrl.pathname.startsWith(`${BASE_PATH}/`)) {
    requestUrl.pathname = requestUrl.pathname.slice(BASE_PATH.length);
  }
  if (requestUrl.pathname === "/dailynews_config.js" && ["GET", "HEAD"].includes(request.method)) {
    send(response, 200, request.method === "HEAD" ? "" : `window.DAILYNEWS_CONFIG = ${JSON.stringify(PUBLIC_CONFIG)};\n`, "text/javascript; charset=utf-8", { "Cache-Control": "no-store" });
    return;
  }
  const release = activeRelease();

  if (requestUrl.pathname === "/health") {
    const body = {
      status: release ? "ok" : "not_ready",
      release: release?.releaseId || null,
      storage: "sqlite",
      port: PORT,
      time: new Date().toISOString(),
    };
    // A credential-free reachability check from the canonical HTTP UI. No job data in this route.
    const probeOrigin = request.headers.origin;
    const check = EDITION === 'interior' && request.method === 'HEAD' && copilotSecureRequest(request)
      && ['http://ieweb01','http://ieweb01:8082'].includes(probeOrigin);
    sendJson(response, release ? 200 : 503, request.method === "HEAD" ? {} : body,
      check ? {'Access-Control-Allow-Origin': probeOrigin, Vary:'Origin'} : {});
    return;
  }

  if (requestUrl.pathname.startsWith("/api/")) {
    try {
      await handleApi(request, response, requestUrl);
    } catch (error) {
      log(`API error ${request.method} ${requestUrl.pathname}: ${error.stack || error.message}`);
      if (!response.headersSent) {
        apiError(
          response,
          Number(error.status) || 500,
          "server_error",
          Number(error.status) < 500 ? error.message : "Internal server error.",
        );
      } else {
        response.end();
      }
    }
    return;
  }

  if (request.method !== "GET" && request.method !== "HEAD") {
    send(response, 405, "Method Not Allowed", "text/plain; charset=utf-8", {
      Allow: "GET, HEAD",
    });
    return;
  }

  if (!release) {
    send(
      response,
      503,
      "DailyNews has no active release.",
      "text/plain; charset=utf-8",
    );
    return;
  }

  try {
    await serveFile(request, response, release.releaseDir, requestUrl.pathname);
  } catch (error) {
    log(`Static file error: ${error.message}`);
    if (!response.headersSent) send(response, 500, "Internal server error", "text/plain; charset=utf-8");
    else response.destroy(error);
  }
});

server.on("error", (error) => {
  log(`Server error: ${error.stack || error.message}`);
  process.exitCode = 1;
});

server.listen(PORT, HOST, () => {
  log(`DailyNews listening on http://${HOST}:${server.address().port}`);
});

function shutdown(signal) {
  log(`Received ${signal}; shutting down`);
  publicCopilotAnswers.close();
  void copilotService?.close();
  server.close(() => {
    sharedIdentity?.close();
    db.close();
    process.exit(0);
  });
  setTimeout(() => process.exit(1), 5000).unref();
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
