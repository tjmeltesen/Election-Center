# class RootController:
def root_controller() -> bytes:
    file = open("views/test.html").read()
    return bytes(file, 'utf-8')
