-- -----------------------------------------------------
-- Table: state
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS state (
    state_id    INT AUTO_INCREMENT PRIMARY KEY,
    state_code  CHAR(2)      NOT NULL UNIQUE,
    state_name  VARCHAR(255) NOT NULL UNIQUE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: county
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS county (
    county_id   INT AUTO_INCREMENT PRIMARY KEY,
    state_id    INT          NOT NULL,
    county_name VARCHAR(255) NOT NULL,
    UNIQUE (state_id, county_name),
    INDEX (state_id),
    FOREIGN KEY (state_id) REFERENCES state(state_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: city
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS city (
    city_id   INT AUTO_INCREMENT PRIMARY KEY,
    county_id INT          NOT NULL,
    city_name VARCHAR(255) NOT NULL,
    UNIQUE (county_id, city_name),
    INDEX (county_id),
    FOREIGN KEY (county_id) REFERENCES county(county_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: electoral_constituency
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS electoral_constituency (
    constituency_id   INT AUTO_INCREMENT PRIMARY KEY,
    city_id           INT          NOT NULL,
    constituency_name VARCHAR(255) NOT NULL,
    UNIQUE (city_id, constituency_name),
    UNIQUE (constituency_id, city_id),
    INDEX (city_id),
    FOREIGN KEY (city_id) REFERENCES city(city_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: precinct
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS precinct (
    precinct_id     INT AUTO_INCREMENT PRIMARY KEY,
    city_id         INT          NOT NULL,
    constituency_id INT          NULL,
    precinct_name   VARCHAR(255) NOT NULL,
    UNIQUE (city_id, precinct_name),
    INDEX (city_id),
    FOREIGN KEY (city_id) REFERENCES city(city_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    FOREIGN KEY (constituency_id, city_id)
        REFERENCES electoral_constituency(constituency_id, city_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: role
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS role (
    role_id   INT AUTO_INCREMENT PRIMARY KEY,
    role_name VARCHAR(100) NOT NULL UNIQUE -- 'Administrator', 'Poll Manager', 'Voter'
) ENGINE=InnoDB;

INSERT IGNORE INTO role (role_name) VALUES ('Administrator'), ('Poll Manager'), ('Voter');

-- -----------------------------------------------------
-- Table: account
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS account (
    user_id              INT AUTO_INCREMENT PRIMARY KEY,
    role_id              INT         NOT NULL,
    precinct_id          INT         NULL,
    account_status       VARCHAR(50) NOT NULL,
    must_change_password BOOLEAN     NOT NULL DEFAULT FALSE,
    failed_attempts      INT         NOT NULL DEFAULT 0,
    locked_until         DATETIME    NULL,
    INDEX (role_id),
    INDEX (precinct_id),
    INDEX ix_account_role_status (role_id, account_status), 
    FOREIGN KEY (role_id) REFERENCES role(role_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    FOREIGN KEY (precinct_id) REFERENCES precinct(precinct_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: user_record
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS user_record (
    record_id     INT AUTO_INCREMENT PRIMARY KEY,
    user_id       INT          NOT NULL UNIQUE,
    email         VARCHAR(255) NOT NULL UNIQUE,
    phone         VARCHAR(50)  NULL UNIQUE, 
    carrier       VARCHAR(100) NOT NULL,        
    password_hash VARCHAR(255) NOT NULL,
    name          VARCHAR(255) NOT NULL,
    dob           DATE         NULL,
    INDEX (user_id),
    INDEX ix_user_record_dob (dob), 
    FOREIGN KEY (user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB;


-- -----------------------------------------------------
-- Table: address
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS address (
    address_id INT AUTO_INCREMENT PRIMARY KEY,
    user_id    INT          NOT NULL UNIQUE,
    city_id    INT          NULL, 
    street     VARCHAR(255) NOT NULL,
    zip        VARCHAR(5)   NULL,
    zip_plus4  VARCHAR(4)   NULL,
    verified   BOOLEAN      NOT NULL DEFAULT FALSE,
    INDEX (city_id),
    INDEX ix_address_zip (zip), 
    FOREIGN KEY (user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (city_id) REFERENCES city(city_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: session
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS session (
    session_id         INT AUTO_INCREMENT PRIMARY KEY,
    session_token_hash CHAR(64) NOT NULL UNIQUE, 
    user_id            INT      NOT NULL,
    created_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at         DATETIME NOT NULL,
    revoked_at         DATETIME NULL,
    INDEX (user_id),
    FOREIGN KEY (user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: password_reset
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS password_reset (
    reset_id   INT AUTO_INCREMENT PRIMARY KEY,
    user_id    INT               NOT NULL,
    code_hash  CHAR(64)          NOT NULL, 
    session_token_hash CHAR(64)  NOT NULL UNIQUE,
    verified_at DATETIME        NULL,
    expires_at DATETIME          NOT NULL,
    attempts   SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    used_at    DATETIME          NULL,
    created_at DATETIME          NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX (user_id),
    FOREIGN KEY (user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: election
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS election (
    election_id INT AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(255) NOT NULL,
    start_date  DATETIME     NOT NULL,
    end_date    DATETIME     NOT NULL
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: election_precinct
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS election_precinct (
    election_id INT NOT NULL,
    precinct_id INT NOT NULL,
    PRIMARY KEY (election_id, precinct_id),
    INDEX (election_id),
    INDEX (precinct_id),
    FOREIGN KEY (election_id) REFERENCES election(election_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (precinct_id) REFERENCES precinct(precinct_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: election_eligibility
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS election_eligibility (
    election_id  INT        NOT NULL,
    user_id      INT        NOT NULL,
    zip_at_start VARCHAR(5) NOT NULL,
    PRIMARY KEY (election_id, user_id),
    INDEX (election_id),
    INDEX (user_id),
    FOREIGN KEY (election_id) REFERENCES election(election_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB;
-- -----------------------------------------------------
-- Table: profile_request
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS profile_request (
    request_id           INT AUTO_INCREMENT PRIMARY KEY,
    applicant_user_id    INT          NOT NULL,
    reviewer_user_id     INT          NULL,
    request_status       VARCHAR(50)  NOT NULL,
    submitted_at         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at          DATETIME     NULL,
    notification_outcome VARCHAR(100) NULL,
    decision_notes       TEXT         NULL,
    UNIQUE KEY uq_profile_request_applicant (applicant_user_id),
    INDEX (reviewer_user_id),
    FOREIGN KEY (applicant_user_id) REFERENCES account(user_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (reviewer_user_id) REFERENCES account(user_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: identification_evidence
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS identification_evidence (
    evidence_id                  INT AUTO_INCREMENT PRIMARY KEY,
    request_id                   INT          NOT NULL,
    document_type                VARCHAR(100) NOT NULL,
    document_reference           VARCHAR(500) NOT NULL, 
    encrypted_id_value           VARCHAR(500) NULL,
    verification_result          VARCHAR(100) NULL,
    verified_by_user_id          INT          NULL,
    verified_at                  DATETIME     NULL,
    INDEX (request_id),
    INDEX (verified_by_user_id),
    FOREIGN KEY (request_id) REFERENCES profile_request(request_id)
        ON DELETE CASCADE ON UPDATE CASCADE,
    FOREIGN KEY (verified_by_user_id) REFERENCES account(user_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB;

-- -----------------------------------------------------
-- Table: audit_event
-- -----------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_event (
    audit_id                INT AUTO_INCREMENT PRIMARY KEY,
    actor_user_id           INT          NULL,
    affected_user_id        INT          NULL,
    request_id              INT          NULL,
    action                  TEXT         NOT NULL,
    occurred_at             DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    table_name              VARCHAR(100) NULL,
    row_id                  INT          NULL,
    result_count            INT          NULL,
    redacted_change_summary TEXT         NULL,
    INDEX (actor_user_id),
    INDEX (affected_user_id),
    INDEX ix_audit_actor_action_time (actor_user_id, action(32), occurred_at), 
    INDEX (request_id),
    FOREIGN KEY (request_id) REFERENCES profile_request(request_id)
        ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB;