from elections.auth import passwords, views
from elections.data import userdata

MAX_ATTEMPTS = 3 #or whatever Raman answered with I can't find them rn

def login(username: str, password: str): #returns a view
    user = userdata.get_user(username)
    if user is None:
        return views.credentials_incorrect_view(username)
    if user.failed_attempts >= MAX_ATTEMPTS:
        return views.account_lockout_view()
    if not passwords.verify_password(password, user.salt, user.password_hash):
        #record failed attempt (need a userdata func)
        return views.credentials_incorrect_view(username)
    #reset attempts (probably also need a userdata func)
    return views.show_voter_homepage(username)