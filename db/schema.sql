CREATE TABLE IF NOT EXISTS users (
    username        VARCHAR(255) PRIMARY KEY,
    password_hash   BINARY(80)   NOT NULL,      -- note that this doesn't store hash settings only hash + salt, so we cannot change scrypt settings later
    address         VARCHAR(255),
    email           VARCHAR(255) NOT NULL UNIQUE,
    phone           VARCHAR(255) UNIQUE,        -- no hyphens only digits
    failed_attempts INT          NOT NULL DEFAULT 0,
    locked_until    DATETIME     NULL
);

CREATE TABLE IF NOT EXISTS password_reset (
    reset_id     INT AUTO_INCREMENT PRIMARY KEY,
    username    VARCHAR(255) NOT NULL,
    code_hash   CHAR(64)     NOT NULL,          -- SHA-256 hex of the 6-digit code
    expires_at  DATETIME     NOT NULL,          -- UTC
    attempts    SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    used_at     DATETIME     NULL,
    created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX (username),
    FOREIGN KEY (username) REFERENCES users(username)
        ON DELETE CASCADE ON UPDATE CASCADE
);