from enum import Enum, auto

from prompt_toolkit import HTML, print_formatted_text, prompt


class Status(Enum):
    SUCCESS = auto()
    ERROR = auto()
    WARNING = auto()

def prompt_Y_n(warning: str | HTML, verb: str):
    print_status(warning, Status.WARNING)
    return prompt(f"{verb} anyway? [Y/n] ").strip().lower() not in ["n", "no"]

def prompt_y_N(warning: str | HTML, verb: str):
    print_status(warning, Status.WARNING)
    return prompt(f"{verb} anyway? [y/N] ").strip().lower() in ["y", "yes"]

def print_status(message: str | HTML, success: Status, end: str = "\n", flush: bool = False):
    match success:
        case Status.SUCCESS:
            prefix = "Success"
            tag = "ansigreen"
        case Status.ERROR:
            prefix = "Error"
            tag = "ansired"
        case Status.WARNING:
            prefix = "Warning"
            tag = "ansiyellow"
        case _:
            raise TypeError("print_status() requires PrintStatus type for success param)")

    if isinstance(message, HTML):
        print_formatted_text(HTML(f"<b><{tag}>{prefix}:</{tag}></b>"), message, end=end, flush=flush)
    else: # don't mess up color codes if message is not HTML
        # probably will remove colorama eventually and not require this anymore?
        print_formatted_text(HTML(f"<b><{tag}>{prefix}:</{tag}></b>"), end=" ")
        print(message, end=end, flush=flush)
