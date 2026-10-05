class UserData:
    def __init__(self, username: str, password_hash: str, address: str, email: str, phone: str):
        self.username = username
        self.password_hash = password_hash
        self.address = address
        self.email = email
        self.phone = phone


    @staticmethod
    def create(username, password, address, email, phone) -> UserData:
        if UserData.get_user(username) != None:
            raise

        # TODO: Implement hash function

        result = UserData(username, password, address, email, phone)
        return result


    @staticmethod
    def get_user(username: str) -> UserData | None:
        pass