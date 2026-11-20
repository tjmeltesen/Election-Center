-- Shared UC02 rows. The test fixture sets @password_hash and the session hashes.

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @admin = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@admin, 'directory-admin@example.com', 'Other', @password_hash, 'Directory Administrator');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@admin_token_hash, @admin, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Poll Manager';
SET @poll = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@poll, 'directory-poll@example.com', 'Other', @password_hash, 'Directory Poll Manager');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@poll_token_hash, @poll, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@voter, 'directory-voter@example.com', 'Other', @password_hash, 'Directory Voter');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@voter_token_hash, @voter, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @listed_admin = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@listed_admin, 'listed-admin@example.com', 'Other', @password_hash, 'Listed Administrator');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Poll Manager';
SET @listed_poll = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@listed_poll, 'listed-poll@example.com', 'Other', @password_hash, 'Listed Poll Manager');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Suspended' FROM role WHERE role_name = 'Voter';
SET @listed_voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@listed_voter, 'listed-voter@example.com', 'Other', @password_hash, 'Listed Voter');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @taken = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, phone, carrier, password_hash, name)
VALUES (@taken, 'taken@example.com', '3195550100', 'VERIZON', @password_hash, 'Taken Account');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @role_voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@role_voter, 'role-voter@example.com', 'Other', @password_hash, 'Role Voter');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @status_voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@status_voter, 'status-voter@example.com', 'Other', @password_hash, 'Status Voter');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @demote = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@demote, 'demote-admin@example.com', 'Other', @password_hash, 'Demote Administrator');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@demote_token_hash, @demote, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @guarded = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@guarded, 'guarded-voter@example.com', 'Other', @password_hash, 'Guarded Voter');
