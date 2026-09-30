import subprocess
from html import escape
from os import environ
from sys import argv

from prompt_toolkit import HTML, print_formatted_text

from fpga_sim.client__paths import docker_tag_filepath, top_folder


def print_error(text: str):
    print_formatted_text(HTML(f"<ansired><b>•</b></ansired> Error: {escape(text)}"))

def print_success(text: str):
    print_formatted_text(HTML(f"<ansigreen><b>•</b></ansigreen> {escape(text)}"))

def build_native(arch: str, image_name: str):
    print(f"Building {image_name} for {arch}.")
    try:
        subprocess.check_call(["docker", "buildx", "build", "-t", image_name, "."], cwd=top_folder)
    except subprocess.CalledProcessError:
        print_error(f"Native {arch} build failed (see Docker errors above)!")
        exit(1)
    else:
        print_success(f"Native {arch} build of {image_name} was successful!")

def build_all(image_name: str):
    print(f"Building {image_name} for ARM and x86 (forcing sequential builds "
          "for performance).")
    envvars = environ.copy() | {"COMPOSE_PARALLEL_LIMIT": "1"}
    try:
        subprocess.check_call(["docker", "buildx", "build", "--platform", "linux/amd64,linux/arm64", "-t", image_name, "."], env=envvars, cwd=top_folder)
    except subprocess.CalledProcessError:
        print_error(f"One or both of the builds failed (see Docker errors above)!")
        exit(1)
    else:
        print_success(f"Both builds of {image_name} were successful!")


def main():
    native_architecture = subprocess.run(["docker", "info", "--format", "'{{ .Architecture }}'"], stdout=subprocess.PIPE, check=True).stdout.decode()
    native_architecture = native_architecture.strip().strip("'") # has outer single quotes
    if native_architecture == "x86_64":
        native_architecture = "x86"
    elif native_architecture == "aarch64":
        native_architecture = "ARM"
    else:
        print_error(f"Unrecognized architecture reported by Docker: {native_architecture}. Quitting!")
        exit(1)

    tag = docker_tag_filepath.read_text().strip()
    image_name = f"ghcr.io/theharmonicrealm/fpga-sim-server:{tag}"

    try:
        match argv:
            case [_]:
                build_native(native_architecture, image_name)
            case [_, "all"]:
                build_all(image_name)
            case _:
                print_error("Invalid argument. Either takes no arguments to build for "
                    f"this computer's architecture ({native_architecture}), "
                    "or \"all\" to build in parallel for both ARM and x86")
                exit(1)
    except KeyboardInterrupt:
        print_error("User canceled with ctrl-C")
        exit(1) # don't print that

if __name__ == "__main__":
    main()