import mysql.connector

class DBService:
    db = mysql.connector.connect(
        host="localhost",
        user="root",
        password="password", # TODO parameterize
        database="fall2026elections"
    )
    cursor = db.cursor()