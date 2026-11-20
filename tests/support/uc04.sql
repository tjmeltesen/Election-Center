INSERT INTO state (state_code, state_name) VALUES ('IA', 'Iowa');
SET @iowa = LAST_INSERT_ID();
INSERT INTO state (state_code, state_name) VALUES ('IL', 'Illinois');
SET @illinois = LAST_INSERT_ID();

INSERT INTO county (state_id, county_name) VALUES (@iowa, 'Johnson');
SET @johnson = LAST_INSERT_ID();
INSERT INTO county (state_id, county_name) VALUES (@iowa, 'Linn');
SET @linn = LAST_INSERT_ID();
INSERT INTO county (state_id, county_name) VALUES (@illinois, 'Cook');
SET @cook = LAST_INSERT_ID();

INSERT INTO city (county_id, city_name) VALUES (@johnson, 'Iowa City');
SET @iowa_city = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@johnson, 'Coralville');
SET @coralville = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@linn, 'Cedar Rapids');
SET @cedar_rapids = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@cook, 'Chicago');
SET @chicago = LAST_INSERT_ID();

INSERT INTO precinct (city_id, precinct_name) VALUES (@iowa_city, 'IC-1');
SET @ic1 = LAST_INSERT_ID();
INSERT INTO precinct (city_id, precinct_name) VALUES (@iowa_city, 'IC-2');
SET @ic2 = LAST_INSERT_ID();
INSERT INTO precinct (city_id, precinct_name) VALUES (@coralville, 'CV-1');
SET @cv1 = LAST_INSERT_ID();
INSERT INTO precinct (city_id, precinct_name) VALUES (@cedar_rapids, 'CR-1');
SET @cr1 = LAST_INSERT_ID();
INSERT INTO precinct (city_id, precinct_name) VALUES (@chicago, 'CH-1');
SET @ch1 = LAST_INSERT_ID();

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ic1, 'Approved' FROM role WHERE role_name = 'Administrator';
SET @admin = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@admin, 'search-admin@example.com', 'Other', @password_hash, 'Anderson Admin', '1980-01-01');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@admin, @iowa_city, '1 Admin St', '52240');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@admin_token_hash, @admin, '2030-01-01 00:00:00');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ic1, 'Approved' FROM role WHERE role_name = 'Poll Manager';
SET @poll = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@poll, 'search-poll@example.com', 'Other', @password_hash, 'Pat Anderson', '1980-01-01');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@poll, @iowa_city, '2 Poll St', '52240');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@poll_token_hash, @poll, '2030-01-01 00:00:00');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ic1, 'Approved' FROM role WHERE role_name = 'Voter';
SET @signed_in_voter = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, phone, carrier, password_hash, name, dob)
VALUES (@signed_in_voter, 'alice@example.com', '3195550101', 'VERIZON', @password_hash, 'Alice Anderson', '1990-05-01');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@signed_in_voter, @iowa_city, '10 Clinton St', '52240');
INSERT INTO session (session_token_hash, user_id, expires_at)
VALUES (@voter_token_hash, @signed_in_voter, '2030-01-01 00:00:00');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ic2, 'Approved' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, phone, carrier, password_hash, name, dob)
VALUES (@v, 'bob@example.com', '3195550102', 'VERIZON', @password_hash, 'Bob Brown', '2008-11-08');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @iowa_city, '20 Dubuque St', '52245');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @cv1, 'Pending' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'carol@example.com', 'Other', @password_hash, 'Carol Clark', '2008-11-09');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @coralville, '30 First Ave', '52241');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @cr1, 'Approved' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'dan@example.com', 'Other', @password_hash, 'Dan Davis', '1950-01-15');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @cedar_rapids, '40 Second Ave', '52401');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ch1, 'Suspended' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'erin@example.com', 'Other', @password_hash, 'Erin Evans', '1985-07-20');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @chicago, '50 State St', '60601');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ic1, 'Denied' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'frank@example.com', 'Other', @password_hash, 'Frank Anderson', '1972-03-03');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @iowa_city, '60 Gilbert St', '52240');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @cv1, 'Approved' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'grace@example.com', 'Other', @password_hash, 'Grace O''Neil', '2000-02-29');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @coralville, '70 Fifth St', '52241');

INSERT INTO account (role_id, precinct_id, account_status)
SELECT role_id, @ch1, 'Approved' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name, dob)
VALUES (@v, 'ivy@example.com', 'Other', @password_hash, 'Ivy Under_score', '1999-12-31');
INSERT INTO address (user_id, city_id, street, zip) VALUES (@v, @chicago, '80 Lake St', '60601');

INSERT INTO account (role_id, account_status)
SELECT role_id, 'Pending' FROM role WHERE role_name = 'Voter';
SET @v = LAST_INSERT_ID();
INSERT INTO user_record (user_id, email, carrier, password_hash, name)
VALUES (@v, 'jack@example.com', 'Other', @password_hash, 'Jack Nobody');