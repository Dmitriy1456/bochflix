-- Идемпотентная схема базы данных пользователей и сессий авторизации.
-- При каждом подключении в приложении включается PRAGMA foreign_keys = ON;
-- При создании БД включается PRAGMA journal_mode = WAL;
-- Таблица фильмов находится в отдельной БД (MOVIES_DB_PATH), поэтому
-- колонка movie_id хранится без внешнего ключа и проверяется в приложении.
-- Все временные метки хранятся в UTC в формате ISO 8601 (YYYY-MM-DDTHH:MM:SS.ffffffZ).

CREATE TABLE IF NOT EXISTS Users (
    UID         TEXT PRIMARY KEY,
    Login       TEXT NOT NULL,
    Password    TEXT NOT NULL,
    Role        TEXT NOT NULL DEFAULT 'User' CHECK (Role IN ('User', 'Admin')),
    Link_Status TEXT DEFAULT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_login_nocase
    ON Users (Login COLLATE NOCASE);

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_link_status
    ON Users (Link_Status)
    WHERE Link_Status IS NOT NULL;

CREATE TABLE IF NOT EXISTS History (
    UID        TEXT NOT NULL,
    movie_id   INTEGER NOT NULL,
    Time_code  INTEGER NOT NULL DEFAULT 0 CHECK (Time_code >= 0),
    Updated_At TEXT NOT NULL,
    Finished   INTEGER NOT NULL DEFAULT 0 CHECK (Finished IN (0, 1)),
    Season     INTEGER DEFAULT NULL CHECK (Season IS NULL OR Season >= 1),
    Episode    INTEGER DEFAULT NULL CHECK (Episode IS NULL OR Episode >= 1),
    PRIMARY KEY (UID, movie_id),
    FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_history_uid_updated
    ON History (UID, Updated_At DESC);

CREATE TABLE IF NOT EXISTS Episode_History (
    UID        TEXT NOT NULL,
    movie_id   INTEGER NOT NULL,
    Season     INTEGER NOT NULL CHECK (Season >= 1),
    Episode    INTEGER NOT NULL CHECK (Episode >= 1),
    Time_code  INTEGER NOT NULL DEFAULT 0 CHECK (Time_code >= 0),
    Updated_At TEXT NOT NULL,
    Finished   INTEGER NOT NULL DEFAULT 0 CHECK (Finished IN (0, 1)),
    PRIMARY KEY (UID, movie_id, Season, Episode),
    FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_episode_history_uid_movie_updated
    ON Episode_History (UID, movie_id, Updated_At DESC, Season DESC, Episode DESC);

CREATE TABLE IF NOT EXISTS Favorites_Link (
    UID      TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Added_At TEXT NOT NULL,
    PRIMARY KEY (UID, movie_id),
    FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_favorites_link_uid_added
    ON Favorites_Link (UID, Added_At DESC);

CREATE TABLE IF NOT EXISTS Watch_Later (
    UID      TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Added_At TEXT NOT NULL,
    PRIMARY KEY (UID, movie_id),
    FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_watch_later_uid_added
    ON Watch_Later (UID, Added_At DESC);

CREATE TABLE IF NOT EXISTS Refresh_Tokens (
    token_hash  TEXT PRIMARY KEY,
    uid         TEXT NOT NULL,
    family_id   TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    revoked_at  TEXT DEFAULT NULL,
    created_at  TEXT NOT NULL,
    replaced_by TEXT DEFAULT NULL,
    FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_refresh_tokens_uid
    ON Refresh_Tokens (uid);

CREATE INDEX IF NOT EXISTS idx_refresh_tokens_family_id
    ON Refresh_Tokens (family_id);

CREATE INDEX IF NOT EXISTS idx_refresh_tokens_expires_at
    ON Refresh_Tokens (expires_at);

CREATE TABLE IF NOT EXISTS Access_Blacklist (
    jti        TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_access_blacklist_expires_at
    ON Access_Blacklist (expires_at);

CREATE TABLE IF NOT EXISTS Shorts_Reactions (
    uid        TEXT NOT NULL,
    shorts_id  INTEGER NOT NULL,
    reaction   INTEGER NOT NULL CHECK (reaction IN (1, -1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (uid, shorts_id),
    FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shorts_reactions_short_reaction
    ON Shorts_Reactions (shorts_id, reaction);

CREATE TABLE IF NOT EXISTS Shorts_Saved (
    uid       TEXT NOT NULL,
    shorts_id INTEGER NOT NULL,
    added_at  TEXT NOT NULL,
    PRIMARY KEY (uid, shorts_id),
    FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shorts_saved_uid_added
    ON Shorts_Saved (uid, added_at DESC);

CREATE TABLE IF NOT EXISTS Shorts_Points (
    uid          TEXT NOT NULL,
    shorts_id    INTEGER NOT NULL,
    movie_id     INTEGER NOT NULL,
    contribution INTEGER NOT NULL CHECK (contribution BETWEEN -2 AND 2),
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (uid, shorts_id),
    FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shorts_points_uid_movie
    ON Shorts_Points (uid, movie_id);

CREATE INDEX IF NOT EXISTS idx_shorts_points_movie
    ON Shorts_Points (movie_id);

CREATE INDEX IF NOT EXISTS idx_shorts_points_shorts
    ON Shorts_Points (shorts_id);

CREATE TABLE IF NOT EXISTS Movie_Points (
    movie_id   INTEGER PRIMARY KEY,
    points     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_users_before_delete_movie_points
BEFORE DELETE ON Users
BEGIN
    UPDATE Movie_Points
    SET points = points - COALESCE(
            (SELECT SUM(sp.contribution)
             FROM Shorts_Points sp
             WHERE sp.uid = OLD.UID AND sp.movie_id = Movie_Points.movie_id),
            0
        ),
        updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
    WHERE movie_id IN (
        SELECT DISTINCT sp.movie_id
        FROM Shorts_Points sp
        WHERE sp.uid = OLD.UID
    );
END;
