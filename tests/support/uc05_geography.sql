INSERT INTO state (state_code, state_name) VALUES ('IA', 'Iowa');
SET @iowa = LAST_INSERT_ID();
INSERT INTO state (state_code, state_name) VALUES ('NE', 'Nebraska');
SET @nebraska = LAST_INSERT_ID();

INSERT INTO county (state_id, county_name) VALUES (@iowa, 'Johnson');
SET @johnson = LAST_INSERT_ID();
INSERT INTO county (state_id, county_name) VALUES (@iowa, 'Linn');
SET @linn = LAST_INSERT_ID();
INSERT INTO county (state_id, county_name) VALUES (@nebraska, 'Douglas');
SET @douglas = LAST_INSERT_ID();

INSERT INTO city (county_id, city_name) VALUES (@johnson, 'Iowa City');
SET @iowa_city = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@johnson, 'Coralville');
SET @coralville = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@linn, 'Cedar Rapids');
SET @cedar_rapids = LAST_INSERT_ID();
INSERT INTO city (county_id, city_name) VALUES (@douglas, 'Omaha');
SET @omaha = LAST_INSERT_ID();

INSERT INTO electoral_constituency (city_id, constituency_name)
VALUES (@iowa_city, 'District 1');
SET @district_1 = LAST_INSERT_ID();
INSERT INTO electoral_constituency (city_id, constituency_name)
VALUES (@iowa_city, 'District 2');
SET @district_2 = LAST_INSERT_ID();
INSERT INTO electoral_constituency (city_id, constituency_name)
VALUES (@omaha, 'District 1');

INSERT INTO precinct (city_id, constituency_id, precinct_name)
VALUES (@iowa_city, @district_1, 'Precinct 1');
SET @precinct_1 = LAST_INSERT_ID();
INSERT INTO precinct (city_id, constituency_id, precinct_name)
VALUES (@iowa_city, NULL, 'Precinct 2');
INSERT INTO precinct (city_id, constituency_id, precinct_name)
VALUES (@coralville, NULL, 'Precinct 3');

INSERT INTO state (state_code, state_name) VALUES ('ZZ', 'Zed');
INSERT INTO county (state_id, county_name) VALUES (@iowa, 'Tempshire');

UPDATE account SET precinct_id = @precinct_1
WHERE user_id = (SELECT user_id FROM user_record WHERE email = 'geo-voter@example.com');
INSERT INTO election (name, start_date, end_date)
VALUES ('Test', '2030-01-01', '2030-01-02');
INSERT INTO election_precinct (election_id, precinct_id)
VALUES (LAST_INSERT_ID(), @precinct_1);
INSERT INTO address (user_id, city_id, street)
SELECT user_id, @iowa_city, '1 Main St' FROM user_record
WHERE email = 'geo-voter@example.com';
