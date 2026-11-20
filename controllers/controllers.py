# class RootController:

from controllers.base.rendering import VIEWS_PAGES


def root_controller() -> bytes:
    return (VIEWS_PAGES / "test.html").read_bytes()


def not_found_controller() -> bytes:
    return (VIEWS_PAGES / "404.html").read_bytes()
