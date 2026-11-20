INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @admin = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@admin, 'geo-admin@example.com', 'Other', @password_hash, 'Geo Administrator');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@admin_token_hash, @admin, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Poll Manager';
SET @poll = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@poll, 'geo-poll@example.com', 'Other', @password_hash, 'Geo Poll Manager');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@poll_token_hash, @poll, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@voter, 'geo-voter@example.com', 'Other', @password_hash, 'Geo Voter');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@voter_token_hash, @voter, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Suspended' FROM role WHERE role_name = 'Poll Manager';
SET @suspended = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@suspended, 'geo-suspended@example.com', 'Other', @password_hash, 'Geo Suspended');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@suspended_token_hash, @suspended, '2030-01-01 00:00:00');
