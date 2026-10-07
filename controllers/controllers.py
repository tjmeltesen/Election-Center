# class RootController:
def root_controller() -> bytes:
    file = open("views/register_form.html").read()
    return bytes(file, 'utf-8')
