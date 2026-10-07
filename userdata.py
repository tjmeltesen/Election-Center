import mysql.connector

db = mysql.connector.connect(
  host="localhost",
  user="root",
  password="password", # TODO parameterize
  database="fall2026elections"
)
cursor = db.cursor()

class UserData:
    def __init__(self, username: str, password_hash: str, address: str, email: str, phone: str):
        self.username = username
        self.password_hash = password_hash
        self.address = address
        self.email = email
        self.phone = phone


    def validate(self):
        return (
            len(self.username) > 0
            and len(self.password_hash) == 80
        )


    @staticmethod
    def create(username: str, password_hash: str, address: str, email: str, phone: str) -> "UserData | None":
        result = UserData(username, password_hash, address, email, phone)
        if not result.validate():
            return None
        
        cursor.execute(
            "INSERT INTO Users (username, passwordHash, address, email, phone) VALUES (%s, %s, %s, %s, %s)",
            (username, password_hash, address, email, phone)
        )
        db.commit()

        return result


    @staticmethod
    def get_user(username: str) -> "UserData | None":
        cursor.execute("SELECT * FROM Users WHERE username = %s", [username])
        return cursor.fetchone()


    def update(self):
        cursor.execute(
            """
            UPDATE Users SET (username, passwordHash, address, email, phone)
            VALUES (%s, %s, %s, %s, %s)
            WHERE username = (%s)
            """,
            (self.username, self.password_hash, self.address, self.email, self.phone)
        )
        db.commit()


    def remove(self):
        cursor.execute("DELETE FROM Users WHERE username = %s", self.username)
        db.commit()
    