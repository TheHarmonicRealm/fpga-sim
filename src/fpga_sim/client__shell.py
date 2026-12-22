import ast
import base64
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
from html import escape
from pathlib import Path
from sys import argv
from tomllib import TOMLDecodeError
from typing import IO, Literal, NoReturn, override

from prompt_toolkit import HTML, PromptSession, print_formatted_text, prompt
from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    NestedCompleter,
    WordCompleter,
)
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.shortcuts import CompleteStyle, clear

from fpga_sim.client__paths import (
    board_data,
    docker_tag_filepath,
    live_sim_folder,
    settings_toml,
    testbench_folder,
    top_folder,
    user_board_data,
    waveforms_folder,
)
from fpga_sim.shared__util import (
    AckMessage,
    AnyCommand,
    BuildLiveCommand,
    ErrorMessage,
    NamedFile,
    StartLiveCommand,
    WaveformSimCommand,
    big_receive,
    deserialize_dataclass,
    indent_text,
    receive_error_or_ack,
    send_message,
    serialize_dataclass,
)
from fpga_sim.terminal_util import (
    Status,
    format_path,
    format_str_list,
    pluralize,
    print_status,
    prompt_Y_n,
    prompt_y_N,
)


def maybe_pwsh(args: list):
    '''Puts powershell.exe at the front of a subprocess _CMD list if running
    on Windows. Workaround to use the VS Code CLI without odd issues.'''
    if sys.platform == 'win32':
        return ["powershell.exe"] + args
    else:
        return args

def send_command(command: AnyCommand):
    global sock
    str_command = serialize_dataclass(command)
    sock.send(type(command).CODE.encode())
    send_message(str_command, sock)

def waveform_sim(input_files: list[NamedFile], output_path: Path, folder_name: str):
    global sock, waveform_viewer

    extension = str(output_path).split(".")[-1]
    command = WaveformSimCommand(extension, input_files)
    t1 = time.time()
    send_command(command)

    result = receive_error_or_ack(sock)
    t2 = time.time()
    match result:
        case ErrorMessage(content):
            content = content.strip()
            # TODO: remove srvrsez thing next time I update the container
            #   ErrorMessage should instead have an "is verilator error" flag

            if content.startswith("SRVRSEZ:"):
                # this will only ever trigger if the file's dump call fails
                #   (e.g. it is commented out so client didn't catch it missing)
                print_status(content.removeprefix("SRVRSEZ:"), Status.ERROR)
            else:
                print_formatted_text(colorize(content, f"verilog/testbench/{folder_name}"))
        case AckMessage():
            # print same status on front of line for all
            # must flush or the print ends up weird
            print_status(f"Built and ran testbench in {round((t2 - t1), 3)}s.", Status.SUCCESS, end=" ", flush=True)

            waveform_data = big_receive(sock)
            output_path.write_bytes(waveform_data)

            match waveform_viewer:
                case "code":
                    print_formatted_text(HTML(f"Opening {format_path(output_path)} with VSCode."))
                    subprocess.run(maybe_pwsh(["code", "--reuse-window", output_path]))
                case "gtkwave":
                    print_formatted_text(HTML(f"Opening {format_path(output_path)} in GTKWave."))
                    # gtkwave launches in background. the startup text is stderr
                    subprocess.Popen(["gtkwave", str(output_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                case "surfer":
                    print_formatted_text(HTML(f"Opening {format_path(output_path)} in Surfer."))
                    # run in background and suppress all prints
                    subprocess.Popen(["surfer", str(output_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                case None:
                    print_formatted_text(HTML(f"Saved waveform to {format_path(output_path)}"))

def print_build_errors(error_dicts_str: str, canonical_input: dict[str, int], canonical_output: dict[str, int]):
    # unpack from list. TODO: make this better with a dataclass or something
    evald_list: list[dict[str, int]] = ast.literal_eval(error_dicts_str)
    i_extra_ports, i_wrong_length_ports, i_missing_ports, o_extra_ports, o_wrong_length_ports, o_missing_ports = evald_list

    errors_list: list[str | tuple[str, str]] = []

    def format_port(port: str, width: int | None = None):
        '''Makes an HTML-formatted string representing a port.'''
        if width is not None:
            return f"<b><ansicyan>{port}:{width}</ansicyan></b>"
        else:
            return f"<b><ansicyan>{port}</ansicyan></b>"

    for port, width in i_extra_ports.items():
        errors_list.append(f"Unexpected input port {format_port(port, width)}")

    for port, width in o_extra_ports.items():
        errors_list.append(f"Unexpected output port {format_port(port, width)}")

    for port, width in i_wrong_length_ports.items():
        errors_list.append(f"Input port {format_port(port, None)} should be {pluralize(canonical_input[port], "bit")} wide rather than {width}")
    
    for port, width in o_wrong_length_ports.items():
        errors_list.append(f"Output port {format_port(port, None)} should be {pluralize(canonical_output[port], "bit")} wide rather than {width}")


    for port, width in i_missing_ports.items():
        new_entry = f"Missing input port {format_port(port, width)}"
        if (aliases := port_aliases.get(port)):
            for extra_port, extra_width in i_extra_ports.items():
                if extra_port in aliases and extra_width == width:
                    new_entry = (new_entry, f"rename port {format_port(extra_port)} to {format_port(port)}")
                    break
        errors_list.append(new_entry)

    for port, width in o_missing_ports.items():
        new_entry = f"Missing output port {format_port(port, width)}."
        if (aliases := port_aliases.get(port)):
            for extra_port, extra_width in o_extra_ports.items():
                if extra_port in aliases and extra_width == width:
                    new_entry = (new_entry, f"rename port {format_port(extra_port)} to {format_port(port)}")
                    break
        errors_list.append(new_entry)
    
    print(indent_text("List of IO errors:"))
    for e in errors_list:
        match e:
            case m, s:
                print_formatted_text(HTML(indent_text(f" * {m}", 1)))
                print_formatted_text(HTML(indent_text(f"   <b><ansigreen>Suggestion:</ansigreen></b> {s}?", 1)))
            case m:
                print_formatted_text(HTML(indent_text(f" * {m}", 1)))


def build_live_sim(input_files: list[NamedFile], folder_name: str, mode: str):
    global sock, compiled_program, current_sim, live_sim_hash

    if mode not in simulator_data:
        raise ContinueException(f"There is no simulator named {mode}")
    
    # check if any file seems to contain a call to $write and warn if so
    # TODO: write a cool function to more elegantly turn a list into a phrase
    
    dollars_write_files = [f.name for f in input_files if "$write" in f.content]

    if len(dollars_write_files) == 0:
        pass
    elif len(dollars_write_files) == 1:
        if not prompt_y_N(f"input file {dollars_write_files[0]} appears to contain a $write "
            "call; if your program prints output without a newline at the "
            "end, it is very likely to crash this app.", "Build"):
            return False
    else: # multiple files: print all their names in a nice list
        list_str = ", ".join(dollars_write_files[0:-1]) # all but last one
        if len(dollars_write_files) > 2:
            list_str += "," # Oxford comma
        list_str += f" and {dollars_write_files[-1]}"
        if not prompt_y_N(f"input files {list_str} appear to contain $write "
            "calls; if your program prints output without a newline at the "
            "end, it is very likely to crash this app.", "Build"):
            return False

    print("Generating header...", end="", flush=True)


    command = BuildLiveCommand(input_files, simulator_data[mode]["inputs"], simulator_data[mode]["outputs"])
    t0 = time.time()
    t1 = t0
    send_command(command)

    # header generation
    result = receive_error_or_ack(sock)
    match result:
        case ErrorMessage(content):
            print("failed (see below)")
            print_status("Server returned error message on header generation:", Status.ERROR)
            print_formatted_text(colorize(content, f"verilog/live_sim/{folder_name}"))
            return False
        case AckMessage():
            pass

    t2 = time.time()
    print(f"success ({round((t2 - t1), 3)}s)")

    t1 = t2
    print("Checking ports...", end="", flush=True)

    # port checking
    # all done on server to avoid complex back-and-forth code, while still
    # being able prevention of
    result = receive_error_or_ack(sock)
    match result:
        case ErrorMessage(content):
            # TODO: maybe instead send down computed inputs, have the client
            #   check, and communicate back whether they were good?
            #   currently checked on server to reduce the back-and-forth
            #   this is FINE performance-wise but it's lousy
            print("failed (see below)")
            print_status(HTML("Your program was valid Verilog code, but its "
            " module's inputs and outputs did not match this simulator's "
            "required list; see an example top module at "
            f"<b><ansicyan>{escape(f"./verilog/live_sim/ex_{mode}/top.v")}</ansicyan></b>"
            ), Status.ERROR)
            print_build_errors(content, simulator_data[mode]["inputs"], simulator_data[mode]["outputs"])
            return False
        case AckMessage():
            pass
    t2 = time.time()
    print(f"success ({round((t2 - t1), 3)}s)")
    t1 = t2

    print("Building executable...", end="", flush=True)

    result = receive_error_or_ack(sock)
    t2 = time.time()
    match result:
        case ErrorMessage(content):
            print("failed (see below)")
            print_status("Server returned error message on final build:", Status.ERROR)
            print_formatted_text(colorize(content, f"verilog/live_sim/{folder_name}"))
        case AckMessage():
            print(f"success ({round((t2 - t1), 3)}s)")
            print_status(f"Generated and built in {round((t2 - t0), 3)}s. Run with start_live_sim.", Status.SUCCESS)
            compiled_program = folder_name
            live_sim_hash = hash(repr(files))
            current_sim = mode

def start_live_sim():
    if compiled_program is None or current_sim is None:
        # fixes type checker but not reachable (outer code checks)
        return
    
    command = StartLiveCommand()
    send_command(command)

    # note: this can't fail under normal circumstances; client already would
    # have stopped this if there wasn't a successful build before!
    # the only possible error message is that there isn't one
    result = receive_error_or_ack(sock)

    match result:
        case ErrorMessage(content):
            # should be unreachable (see above)
            print_status(f"{content}", Status.ERROR)
        case AckMessage():
            print_formatted_text(HTML(f"Server started simulation of program "
                f"{format_path(live_sim_folder.joinpath(compiled_program))}. "
                f"Launching board \"{escape(current_sim)}\" now."))
            print_formatted_text(HTML(f"Prints from the Verilog model will be indented and "
                  "<b><ansiblue>bold blue</ansiblue></b>!"))
            # Launch board into in a subprocess.run (fork and wait) and give it
            #   the file number for our server connection socket.
            #   close_fds=False makes it so the child can access it.
            if sys.platform != 'win32':
                subprocess.run(["uv", "run", "-m", f"fpga_sim.boards.{current_sim}", compiled_program, f"{sock.fileno()}"], close_fds=False)
            # On Windows, the socket must be cloned and this needs the child's
            #   PID, so Popen is necessary.
            else:
                live_sim_process = subprocess.Popen(["uv", "run", "-m", f"fpga_sim.boards.{current_sim}", compiled_program], stdin=subprocess.PIPE, close_fds=False)
                child_pipe: IO[bytes] = live_sim_process.stdin # pyright: ignore[reportAssignmentType]
                shareable_socket = sock.share(live_sim_process.pid)
                child_pipe.write(base64.b64encode(shareable_socket))
                child_pipe.close() # send EOF before wait
                live_sim_process.wait()

def is_overwrite(text: str):
    return len(text) >= 2 and "-overwrite".startswith(text) and len(text) <= len("-overwrite")

def get_folder_names(path: Path):
    return [thing for thing in os.listdir(path) if not " " in thing and path.joinpath(thing).is_dir()]

def get_file_names(path: Path):
    return [thing for thing in os.listdir(path) if not " " in thing and not path.joinpath(thing).is_dir()]

class FolderNameCompleter(Completer):
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        super().__init__()

    @override
    def get_completions(self, document: Document, complete_event: CompleteEvent):
        word = document.get_word_before_cursor(WORD=True) # splits only by whitespace (i.e. allows the . in .vcd)
        for thing in get_folder_names(self.folder):
            if thing.startswith(word) and self.folder.joinpath(thing).is_dir():
                yield Completion(thing, start_position=-len(word))

class FileNameCompleter(Completer):
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        super().__init__()

    @override
    def get_completions(self, document: Document, complete_event: CompleteEvent):
        word = document.get_word_before_cursor(WORD=True)
        for thing in get_file_names(self.folder):
            if thing.startswith(word) and thing.endswith((".vcd", ".fst")) and not self.folder.joinpath(thing).is_dir():
                yield Completion(thing, start_position=-len(word))

class WaveformSimCompleter(Completer):
    @override
    def get_completions(self, document: Document, complete_event: CompleteEvent):
        split_line = document.text.split()[1:]
        args_length = len(split_line)
        if document.text.endswith(" "):
            args_length += 1

        # this logic feels a bit off but idk it's magic it works
        if args_length == 0:
            yield from FolderNameCompleter(testbench_folder).get_completions(document, complete_event)
        elif args_length == 1:
            yield from FileNameCompleter(waveforms_folder).get_completions(document, complete_event)

class BuildLiveSimCompleter(Completer):
    @override
    def get_completions(self, document: Document, complete_event: CompleteEvent):
        split_line = document.text.split()[1:]
        args_length = len(split_line)
        if document.text.endswith(" "):
            args_length += 1

        if args_length == 0:
            yield from FolderNameCompleter(live_sim_folder).get_completions(document, complete_event)
        elif args_length == 1:
            yield from WordCompleter(list(simulator_data.keys())).get_completions(document, complete_event)
           
def main_command_completer():
    return NestedCompleter.from_nested_dict(
        {
            "waveform_sim": WaveformSimCompleter(),
            "build_live_sim": BuildLiveSimCompleter(),
            "start_live_sim": None,
            "help": None,
            "exit": None
        }
    )


def get_server_image_tags():
    args = ["docker", "image", "ls", "ghcr.io/theharmonicrealm/fpga-sim-server", "--format", "{{.Tag}}"]
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    match proc.returncode:
        case 0:
            tags = proc.stdout.decode().strip()
            if len(tags) == 0:
                return None
            else:
                return tags.splitlines()
        case _:
            raise RuntimeError("docker image ls command failed.")
    
def get_latest_container_port(tag: str):
    '''Gets the port of the latest-started Docker server container.
    Error if there are no containers open or if Docker seems to be unopened.'''
    # Command prints string with 0 or more lines of this if successful:
    #   '{container hex id}|0.0.0.0:{port}->9834/tcp, [::]:{port}->9834/tcp'

    args = ["docker", "ps", "--format", "{{.ID}}|{{.Ports}}", "--filter", f"ancestor=ghcr.io/theharmonicrealm/fpga-sim-server:{tag}"]
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    match proc.returncode:
        case 0:
            output = proc.stdout.decode()
            for line in output.splitlines():
                port_string = line.split("|")[1]
                start = len("0.0.0.0:")
                end = port_string.find("->9834")
                return port_string[start:end]
            else:
                raise RuntimeError(f"No container for the server was found running. This means the program failed, not you. Perhaps Docker crashed between starting the program and now?")
        case _:
            raise RuntimeError(f"docker ps command failed; make sure that Docker Desktop is installed and is open.")

def colorize(err: str, folder: str | None = None):
    err = err.lstrip()
    if folder is not None:
        # TODO: don't convert filenames for 'looked in' errors?
        err = re.sub(r"user_inputs/", folder + "/", err)
    # cut off "Error: Exiting due to 1 error(s)"-type lines, we know the idea!
    err = re.sub(r"^.*Error: Exiting due to.*$", "", err, flags=re.MULTILINE)
    # cut off makefile build error line
    err = re.sub(r"^.*Makefile.*$", "", err, flags=re.MULTILINE)
    # remove lines that tell you to use a command e.g. ': ... Suggest see manual; fix the duplicates, or use --top-module to select top.'
    err = re.sub(r"( {8} *:.*use --(\w*)+(-\w*)* to.*\n)*", "", err, flags=re.MULTILINE)

    # remove lines suggesting always_latch or turning off latch lint.
    # PLEASE DO NOT USE LATCHES, KIDS!
    err = re.sub(r"^.*lint_off LATCH.*$", "", err, flags=re.MULTILINE)
    err = re.sub(r"^.*/warn/LATCH.*$", "", err, flags=re.MULTILINE)
    err = re.sub(r"^.*always_latch.*$", "", err, flags=re.MULTILINE)

    # remove Verilator manual line, Verilator specifics not likely relevant
    err = re.sub(r"^.*the manual at.*$\n", "", err, flags=re.MULTILINE)

    # escape HTML, which shouldn't affect next step, in case anything that can
    #   mess up rendering is in the original content
    err = escape(err) 

    # color the individual error/warning lines and replace % with a space
    err = re.sub(r"%(?P<title>\w*(-\w*)?): (?P<content>.*\n( {8} *:.*\n)*)", f"<ansired><b> \\g<title>:</b> \\g<content></ansired>", err)
    # color the line markers and the subsequent number-less pipe lines
    err = re.sub(r"(?P<front1>(\d| )*\|)(?P<content>.*)\n(?P<front2>(\d| )*\|)(?P<content2>.*)", f"<ansiyellow>{r"\g<front1>"}</ansiyellow>\\g<content>\n<ansiyellow>\\g<front2></ansiyellow><ansired><b>\\g<content2></b></ansired>", err)
    return HTML(err.rstrip())

class ContinueException(Exception):
    pass

class SettingsFileIssue(Exception):
    pass

def check_waveform_name(filename: str):
    if not filename.endswith((".vcd", ".fst")):
        raise ContinueException(f'output argument "{filename}" must end with .fst or .vcd')
    if filename != Path(filename).name:
        # will ultimately save directly to a defined output folder
        raise ContinueException(f'output argument "{filename}" is a path, not a pure name (e.g. "wave.fst")')

def is_verilog(filename: str):
    extension = filename.split(".")[-1]
    return extension == "v"# or extension == "sv"

def crawl_input_directory(front_target: str, containing_folder: Path):
    '''Returns a NamedFile for every .v in a folder, and makes sure one with
    front_target as its name exists, and puts at front. Raises ContinueException
    if anything goes wrong (not a folder, missing file) '''
    folder_name = Path(*containing_folder.parts[-3:])

    try:
        # sort so that hashing to verify unchanged is consistent
        all_filenames = sorted(os.listdir(containing_folder))
    except FileNotFoundError:
        raise ContinueException(f"./{folder_name} does not exist")
    except NotADirectoryError:
        raise ContinueException(f"./{folder_name} is a file, not a folder")

    v_filenames = [name for name in all_filenames if is_verilog(name)]

    if len(v_filenames) == 0:
        raise ContinueException(f"./{folder_name} contains no Verilog (.v) files")
    else:
        try:
            v_filenames.remove(front_target)
        except ValueError:
            raise ContinueException(f"./{folder_name} lacks a {front_target} file.")
        v_filenames.insert(0, front_target) # put at front to indicate top to Verilator
        
    file_paths = [containing_folder.joinpath(name) for name in v_filenames]

    return [NamedFile.from_fp(open(file_path, "r"), close_after=True) for file_path in file_paths]

def clickable_filepath(filepath: Path, depth: int):
    return f"./{Path(*filepath.parts[-depth:])}"

def waveform_viewer_wizard():
    print("Which waveform viewer would you like to use? Enter any of these (tab completion is supported):")
    print("* code: VSCode (requires extension, e.g. VaporView or Surfer")
    print("* surfer: Surfer")
    print("* gtkwave: GTKWave")
    print("* none: disable auto-open")
    while True: # loop until they give a good option or enter exit
        try:
            viewer_choice = prompt("-> ", completer=WordCompleter(["code", "gtkwave", "surfer", "none"], sentence=True), complete_style=CompleteStyle.READLINE_LIKE).strip().lower()
        except KeyboardInterrupt:
            error_exit("User exited during waveform viewer selection process.")

        match viewer_choice:
            case "code":
                print("VSCode selected.")
            case "gtkwave":
                print("GTKWave selected.")
            case "surfer":
                print("Surfer selected.")
            case "none":
                print("No viewer chosen. Waveforms will not be automatically opened.")
                viewer_choice = None
            case "exit":
                error_exit("User exited during waveform viewer selection process.")
            case _:
                print("Invalid choice; press tab to see all options.")
                continue
        break # avoided only by _ branch

    top_comment = f'# options: "code", "gtkwave", "surfer", or "none"'
    text = f'waveform_viewer = \"{viewer_choice}\"'
    settings_toml.write_text(f"{top_comment}\n{text}")

    print_formatted_text(HTML(f"Your choice has been saved to {format_path(settings_toml)}"))

    return viewer_choice

def is_docker_open():
    proc = subprocess.run(["docker", "info"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    match proc.returncode:
        case 0:
            return True
        case _:
            return False

def error_exit(message: str | HTML, *, hint: str | HTML | None = None, cmd: str | None = None) -> NoReturn:
    print_status(message, Status.ERROR)

    if hint is not None:
        if cmd is not None:
            print_formatted_text(HTML(f"<ansiyellow>Hint:</ansiyellow> "), hint, ":", sep="")
            print_formatted_text(HTML(" " * (len("Hint: ")) + f"<i>{cmd}</i>"))
        else:
            print_formatted_text(HTML(f"<ansiyellow>Hint:</ansiyellow>"), hint)
    exit(1)

class EmptyTomlException(ValueError):
    pass

def normalize_waveform_viewer(v: str) -> None | Literal['code', 'gtkwave', 'surfer']:
    viewer = v.lower()
    if viewer in ["vscode", "vs code"]:
        viewer = "code"
    if viewer not in ["code", "gtkwave", "surfer", "none"]:
        raise ValueError()
    elif viewer == "none":
        viewer = None # finally convert from string

    return viewer # pyright: ignore[reportReturnType]

def load_settings_from_file() -> None | Literal['code', 'gtkwave', 'surfer']:
    try:
        toml_text = settings_toml.read_text()
    except FileNotFoundError:
        raise SettingsFileIssue(f"{format_path(settings_toml)} doesn't exist")
    except UnicodeDecodeError:
        raise SettingsFileIssue(f"{format_path(settings_toml)} is not text")

    if toml_text.isspace() or len(toml_text) == 0:
        raise SettingsFileIssue(f"{format_path(settings_toml)} is empty")

    try:
        user_settings: dict[str, str] = tomllib.loads(toml_text)
    except TOMLDecodeError:
        raise SettingsFileIssue(f"{format_path(settings_toml)} is invalid TOML")
    
    try:
        waveform_viewer = user_settings["waveform_viewer"]
    except KeyError:
        raise SettingsFileIssue(f"{format_path(settings_toml)}'s waveform_viewer was missing")
    
    try:
        waveform_viewer = normalize_waveform_viewer(waveform_viewer)
    except ValueError:
        raise SettingsFileIssue(f"{format_path(settings_toml)}'s waveform_viewer was invalid \"{waveform_viewer}\"")

    return waveform_viewer

def verify_viewer(viewer: str, proper_name: str):
    if shutil.which(viewer) is not None:
        print(f"{proper_name} is selected to automatically open waveforms.")
    else:
        error_exit(f"<i>{proper_name}</i> could not be found!",
            hint=f"Ensure it's in your path as \"{viewer}\", then relaunch "
            "this program in a new terminal tab.")

def check_vscode_extensions():
    # this is run after shutil.which("code") so no need to check again
    proc = subprocess.run(maybe_pwsh(["code", "--list-extensions"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    match proc.returncode:
        case 0:
            output = proc.stdout.decode().strip()
            if len(output) == 0:
                extensions = []
            else:
                extensions = output.splitlines()
            for e in ["surfer-project.surfer", "lramseyer.vaporview"]:
                if e in extensions:
                    break
            else:
                print_status("VSCode doesn't report having any known waveform "
                "viewer extensions installed (checked for VaporView and "
                "Surfer). Auto-open might not work.", Status.WARNING)
        case _: # really should not happen
            error_exit("<i>code --list-extensions</i> failed!")

if __name__ == "__main__":
    if sys.prefix == sys.base_prefix: # if not in a venv give some guidance
        print("It appears this is being run without using the right uv environment; exiting.")
        if Path(os.getcwd()) != top_folder: # if in the wrong folder give command to get there, too
            print(f"To get to the proper folder run:\n\tcd {shlex.quote(str(top_folder))}")
            print("Then launch the program with:\n\tuv run ./python/client__shell.py")
        else:
            print("Instead run it from here with:\n\tuv run ./python/client__shell.py")
        print("For more info, view the README: https://github.com/TheHarmonicRealm/fpga-sim#Graphical-FPGA-Simulator")
        # TODO: include exported HTML version of README for offline usage?
        exit(1)

    try:
        waveform_viewer = load_settings_from_file()
        print_formatted_text(HTML(f"Loaded viewer setting from {format_path(settings_toml)}"))
    except SettingsFileIssue as e:
        print_formatted_text(HTML(str(e) + ";"), "re-running setup process.")
        waveform_viewer = waveform_viewer_wizard()

    # quit if viewer is not in system path
    match waveform_viewer:
        case "code":
            verify_viewer(waveform_viewer, "VSCode")
            check_vscode_extensions()
        case "gtkwave":
            verify_viewer(waveform_viewer, "GTKWave")
        case "surfer":
            verify_viewer(waveform_viewer, "Surfer")
        case _:
            print("Auto-open is disabled per your setting.")

    try:
        socket_port = int(argv[1])
        docker_mode = False
    except IndexError: # No argument passed
        docker_mode = True

        if not shutil.which("docker"):
            error_exit("Docker is not installed (could not be found in system path).", hint="If you ran the installer, you may need to open a new terminal or restart your computer.")

        if not is_docker_open():
            if sys.platform != 'linux':
                error_exit("Docker is not running.", hint="You can open it from the command line with", cmd="docker desktop start")
            else: # Linux users are probably not on Docker Desktop per instructions
                error_exit("Docker is not running")

        # print("Launching Docker container.")

        required_tag = docker_tag_filepath.read_text().strip()
        
        try:
            available_tags = get_server_image_tags()
        except RuntimeError as e: # very unlikely. hard to have a reasonable hint here
            error_exit(f"Docker is open, but {escape(str(e))}", hint="Try running this program again. This is an unusual error.")

        if available_tags is None:
            error_exit(f"The necessary Docker image (ghcr.io/theharmonicrealm/fpga-sim-server:{escape(required_tag)}) is not installed, under any version", hint="Pull the Docker image by running", cmd=f"docker pull ghcr.io/theharmonicrealm/fpga-sim-server:{escape(required_tag)}")
        elif required_tag not in available_tags:
            error_exit(f"Other versions (tags {format_str_list(available_tags)}) are installed, but required ghcr.io/theharmonicrealm/fpga-sim-server:{escape(required_tag)} is not installed", hint="Update the Docker image by running", cmd=f"docker pull ghcr.io/theharmonicrealm/fpga-sim-server:{escape(required_tag)}")
        # Launch docker:
        #   preexec_fn is part of ignoring ctrl-C
        run_args = ["docker", "run", "--rm", "-p", "0:9834", f"ghcr.io/theharmonicrealm/fpga-sim-server:{required_tag}"]
        if sys.platform != 'win32':
            process = subprocess.Popen(run_args, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, preexec_fn=os.setpgrp)
        else: # setpgrp unavailable on Windows. TODO: figure out equivalent code to ignore on Windows
            process = subprocess.Popen(run_args, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        # wait until first print-out
        out_pipe: IO[str] = process.stdout # pyright: ignore[reportAssignmentType]
        out_pipe.readline()

        # print("Docker container started successfully. Launching client.")
        try:
            socket_port = int(get_latest_container_port(required_tag))
        except RuntimeError as e:
            print_status(str(e), Status.ERROR)
            exit(1)
    except ValueError:
        print(f"Could not convert {argv[1]} to a port number. Exiting.")
        exit(1)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # disable Nagle's algorithm. was a HUGE headache when testing v2
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.set_inheritable(True)
        try:
            sock.connect(("127.0.0.1", socket_port))
            if len(sock.recv(2048).decode()) == 0:
                raise ConnectionError("Not refused, but failed")
        except (ConnectionError, ConnectionRefusedError) as e:
            if docker_mode:
                print("Auto-started container rejected connection for some reason.")
                print("Quitting. Try running again; if it fails again, please contact the developer!")
            else:
                print(f"Failed to connect to the native server that may be running at port {socket_port}. Make sure it is running and that the port number matches what it output!")
            print(f"Original exception: {e}")
            exit(1)

        if docker_mode:
            pass
            # print(f"Connected to automatically-started Docker container running at port {socket_port}")
        else:
            print(f"Connected to native server running at port {socket_port}")

        app = None

        signal.signal(signal.SIGINT, signal.SIG_IGN) # ignore ctrl-C

        try:
            premade_simulators_toml = tomllib.loads(board_data.read_text())
        except TOMLDecodeError, ValueError:
            error_exit(HTML(f"{format_path(board_data)} is corrupted."),
            hint="Unless you intended to tweak the existing live simulation "
            "boards, that file should not be modified and you should revert "
            "all changes to it.")

        full_simulators_toml = premade_simulators_toml

        user_simulators_toml = {}

        if user_board_data.exists():
            try:
                d = user_board_data.read_text()
                if d.isspace() or len(d) == 0:
                    raise EmptyTomlException
                user_simulators_toml |= tomllib.loads(d)
            except EmptyTomlException: # subclass of ValueError so must be top
                print_formatted_text(HTML(f"Ignoring empty {format_path(user_board_data)}"))
            except TOMLDecodeError, ValueError:
                error_exit(HTML(f"{format_path(user_board_data)} is corrupted."),
                hint="Please refer to the premade boards' setup at "
                f"{format_path(user_board_data)}.")

        simulator_data = full_simulators_toml["boards"] | user_simulators_toml.get("boards", {})

        # covers the original constraints file's names for suggestions
        port_aliases = full_simulators_toml["port_aliases"] | user_simulators_toml.get("port_aliases", {})

        # sets up readline-like behavior and selects completer
        sesh = PromptSession("> ", enable_history_search=True, complete_while_typing=False, completer=main_command_completer(), complete_style=CompleteStyle.READLINE_LIKE, history=InMemoryHistory())

        # Store:
        #   * hash of currently-compiled program's source code
        #   * name of currently-compiled program
        #   * what sim it was built for to know which board to load
        compiled_program: str | None = None
        live_sim_hash: int | None = None
        current_sim = None

        while True:
            try:
                command_string: str = sesh.prompt()
            except KeyboardInterrupt:
                continue

            words = command_string.split()
            if len(words) == 0:
                continue

            command = words[0]
            args = words[1:]

            try:
                match command:
                    case "waveform_sim":
                        match args:
                            case [folder, filename, *_]:
                                waveforms_folder.mkdir(exist_ok=True)
                                # not visible at all to user but make the path
                                #   relative instead of absolute.
                                # when debugging I saw the giant full-length
                                #   path passed to Surfer and it made me sad
                                output_path = waveforms_folder.joinpath(filename)

                                overwrite = False

                                if len(args) > 3:
                                    raise ContinueException(f"{command} expects only two or three args")

                                elif(len(args) == 3):
                                    if(is_overwrite(args[2])):
                                        overwrite = True
                                    else:
                                        raise ContinueException(f"{command} last arg should be -overwrite or a shortening of that.")

                                # may raise ContinueException
                                check_waveform_name(filename)
                                
                                if (not overwrite) and output_path.is_file():
                                    raise ContinueException(HTML(f"cannot overwrite existing file {format_path(output_path)}; pass -ov option if you wish to allow overwriting."))

                                files = crawl_input_directory("tb.v", testbench_folder.joinpath(folder))

                                tb_v_file = files[0]

                                if (not "$DUMP_FILENAME" in tb_v_file.content) or (not "$dumpvars" in tb_v_file.content):
                                    raise ContinueException("Testbench does not include necessary "
                                    "dump calls; it must have lines $dumpfile(\"$DUMP_FILENAME\"); "
                                    "AND $dumpvars(0, tb);")
                                elif not "$finish" in tb_v_file.content:
                                    raise ContinueException("Testbench does not include necessary "
                                    "$finish; call at end; it would probably hang forever if "
                                    "it were allowed to run")
                                waveform_sim(files, output_path, folder)
                            case _:
                                raise ContinueException(f"{command} args are <folder> <filename.vcd> [-ov]")
                    case "build_live_sim":
                        match args:
                            case [folder, mode]:
                                files = crawl_input_directory("top.v", live_sim_folder.joinpath(folder))
                                build_live_sim(files, folder, mode)
                            case _:
                                raise ContinueException(f"{command} requires both a folder and simulator")
                    case "start_live_sim":
                        # note: only first is really needed
                        if compiled_program is None or current_sim is None or live_sim_hash is None:
                            raise ContinueException("Can't start live sim because no program has been built yet!")
                        else:
                            test_hash = hash(repr(crawl_input_directory("top.v", live_sim_folder.joinpath(compiled_program))))
                            if test_hash != live_sim_hash:
                                if not prompt_Y_n("it appears your program's files have changed since the last build! You may want to rebuild.", "Run"):
                                    continue
                            start_live_sim()
                    case "exit" | "quit":
                        exit(0)
                    case "help" | "?" | "-h":
                        # TODO: store command help in a reasonable way
                        print("Available commands: \n* build_live_sim <folder>\n* waveform_sim <folder> <filename.vcd> [-overwrite]\n* start_live_sim\n* exit")
                    case "clear" if sys.platform == 'win32' or sys.platform == 'linux':
                        # not needed on Mac (use ⌘K!) but nice on the others
                        clear()
                        print() # extra line to push it down
                    case _:
                        print("Unrecognized command")
            except ContinueException as e:
                message: str | HTML = e.args[0]
                print_status(message, Status.ERROR)
                continue # when help is called or a bad argument is passed
