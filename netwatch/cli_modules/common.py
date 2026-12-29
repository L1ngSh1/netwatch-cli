"""One explicit shared console; consumers never look back into the main entry."""

from collections.abc import Callable
from functools import wraps

from rich.console import Console

console = Console()


def returns_to_main_menu(action: Callable[[], None]) -> Callable[[], None]:
    """Make Ctrl+C anywhere inside a main menu action return to the main menu."""

    @wraps(action)
    def wrapper() -> None:
        try:
            action()
        except KeyboardInterrupt:
            console.print("\n[yellow]已返回主菜单。[/yellow]")

    return wrapper
