-- Shared UC01 rows. The test fixture sets @password_hash and the session hashes.

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @admin = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@admin, 'admin-reviewer@example.com', 'Other', @password_hash, 'Reviewer Administrator');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@admin_token_hash, @admin, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Poll Manager';
SET @poll = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@poll, 'poll-reviewer@example.com', 'Other', @password_hash, 'Reviewer Poll Manager');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@poll_token_hash, @poll, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@voter, 'voter-reviewer@example.com', 'Other', @password_hash, 'Reviewer Voter');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@voter_token_hash, @voter, '2030-01-01 00:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @alice = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@alice, 'alice-north@example.com', 'Other', @password_hash, 'Alice North');
INSERT INTO address (user_id, street, zip) VALUES (@alice, '1 North Street', '00501');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@alice, 'Pending', '2026-11-01 05:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @quinn = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@quinn, 'quinn-voter@example.com', 'Other', @password_hash, 'Quinn Voter');
INSERT INTO address (user_id, street, zip) VALUES (@quinn, '3 Quinn Street', '50301');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@quinn, 'Pending', '2026-11-03 18:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Administrator';
SET @carol = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@carol, 'carol-administrator@example.com', 'Other', @password_hash, 'Carol Administrator');
INSERT INTO address (user_id, street, zip) VALUES (@carol, '2 Carol Street', '00501');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@carol, 'Pending', '2026-11-01 07:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @processed = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@processed, 'processed-pat@example.com', 'Other', @password_hash, 'Processed Pat');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@processed, 'Approved', '2026-10-01 12:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @approve = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@approve, 'approve-applicant@example.com', 'Other', @password_hash, 'Approve Applicant');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@approve, 'Pending', '2026-10-21 12:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @deny = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@deny, 'deny-applicant@example.com', 'Other', @password_hash, 'Deny Applicant');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@deny, 'Pending', '2026-10-21 13:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @quiet = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@quiet, 'quiet-applicant@example.com', 'Other', @password_hash, 'Quiet Applicant');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@quiet, 'Pending', '2026-10-21 14:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @pending_login = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@pending_login, 'pending-login@example.com', 'Other', @password_hash, 'Pending Login');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Denied' FROM role WHERE role_name = 'Voter';
SET @denied_login = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@denied_login, 'denied-login@example.com', 'Other', @password_hash, 'Denied Login');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @approved_voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@approved_voter, 'approved-voter@example.com', 'Other', @password_hash, 'Approved Voter');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Approved' FROM role WHERE role_name = 'Voter';
SET @closed = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@closed, 'closed-applicant@example.com', 'Other', @password_hash, 'Closed Applicant');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@closed, 'Approved', '2026-10-01 12:00:00');
INSERT INTO audit_event (actor_user_id, affected_user_id, action, occurred_at)
VALUES (@admin, @closed, 'approval', '2026-10-01 12:00:00');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @notify = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@notify, 'notify-applicant@example.com', 'Other', @password_hash, 'Notify Applicant');
INSERT INTO profile_request (applicant_user_id, request_status, submitted_at)
VALUES (@notify, 'Pending', '2026-10-21 15:00:00');
