from enum import Enum, auto
from html import escape
from pathlib import Path

from prompt_toolkit import HTML, print_formatted_text, prompt

from fpga_sim.client__paths import top_folder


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

def format_path(filepath: Path, html: bool = True):
    '''Makes a path string that will be clickable from VSCode terminal.
    If path is under fpga-sim, trims off front; otherwise prints absolute.'''
    try:
        p = filepath.relative_to(top_folder)
    except ValueError:
        p = filepath.resolve()

    if html:
        return f"<b><ansicyan>{escape(str(p))}</ansicyan></b>"
    else:
        return f"{p}"

def format_str_list(l: list[str], *, html_escape: bool = False):
    if html_escape: # make new list to avoid mutating input
        l2 = []     # then re-bind local l to the new list
        for s in l:
            l2.append(escape(s))
        l = l2

    if len(l) == 1:
        return l[0]
    elif len(l) == 2:
        return f"{l[0]} and {l[1]}"
    else:
        return f"{", ".join(l[:-1])}, and {l[-1]}"

def pluralize(count: int, word: str, plural_form: str | None = None):
    if plural_form is None:
        plural_form = f"{word}s"

    return f"{count} {word if count == 1 else plural_form}"