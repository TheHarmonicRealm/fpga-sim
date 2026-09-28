# syntax=docker/dockerfile:1

# Run from the fpga-sim directory:
    #### Build for x86 and ARM. Env var at front makes them not run in parallel,
        # which really speeds things up at least on a laptop.
    # COMPOSE_PARALLEL_LIMIT=1 docker buildx build --platform linux/amd64,linux/arm64 -t ghcr.io/theharmonicrealm/fpga-sim-server:{tag} .

    #### Export images in ARM and x86 format after building
    # docker image save --output fpga_sim_image_x86.tar ghcr.io/theharmonicrealm/fpga-sim-server:{tag} --platform linux/amd64
    # docker image save --output fpga_sim_image_ARM.tar ghcr.io/theharmonicrealm/fpga-sim-server:{tag} --platform linux/arm64
    
    #### Load the output of last command onto user machine
    # docker load -i fpga_sim_image_x86.tar
    # docker load -i fpga_sim_image_ARM.tar

    #### Normal build for current platform
    # docker buildx build -t ghcr.io/theharmonicrealm/fpga-sim-server:{tag} .

    #### Push to GitHub:
    #### Log in (enter PAT on password prompt)
    # docker login ghcr.io -u TheHarmonicRealm
    #### Push
    # docker push ghcr.io/theharmonicrealm/fpga-sim-server:{current tag}

FROM ubuntu:26.04@sha256:2260313b31c8c011cd2eebe728008efac1b3982be73eb71348ea2648d2c0e09b
WORKDIR /usr/bin/

# apt-get must always be run this way in Dockerfiles:
    # RUN apt-get update && apt-get install -y --no-install-recommends <packages list>

# Verilator core dependencies, plus git to download it
RUN apt-get update && apt-get install -y --no-install-recommends \
    git help2man perl python3 make autoconf g++ flex bison \
    mold ccache libgoogle-perftools-dev numactl perl-doc \
    git


# All of these are fine if they fail. Ignore with exit 0.
# Could omit, should fail for all Ubuntu images I think, but it feels more respectful of Verilator to not
RUN apt-get update && apt-get install -y --no-install-recommends \
    libfl-dev; exit 0
RUN apt-get update && apt-get install -y --no-install-recommends \
    libfl2; exit 0

# this one is not needed for my purposes but may be required for some GTKWave
# stuff? it fails on Ubuntu 22.04
RUN apt-get update && apt-get install -y --no-install-recommends \
    zlibc; exit 0
# at least the dev one was required to add FST generation support
# (not needed at Verilator compile time -- zlib.h is needed to link at runtime)
RUN apt-get update && apt-get install -y --no-install-recommends zlib1g zlib1g-dev


# Download Verilator source to /usr/bin/
WORKDIR /usr/bin/
# fix git certificate issue
RUN apt-get update && apt-get install -y --no-install-recommends --reinstall \
    ca-certificates
RUN update-ca-certificates
RUN git clone https://github.com/verilator/verilator.git

# Build it
RUN unset VERILATOR_ROOT
WORKDIR verilator
RUN git pull
RUN git tag
# Freeze version. Relies on prints being a certain way, etc. Bad to update unpredictably if rebuild is needed.
RUN git checkout v5.046

RUN autoconf
RUN ./configure 
RUN make -j `nproc`
RUN make install


# Download uv then Python
RUN apt-get update && apt-get install -y --no-install-recommends curl
RUN curl -LsSf https://astral.sh/uv/install.sh | sh

# to find uv -- had issue with paths without manually updating this
ENV PATH="/root/.local/bin:$PATH"



WORKDIR /root/fpga-sim


RUN mkdir user_inputs

RUN mkdir fpga_sim


# get the python version specified by client
# doesn't change much but why hardcode it in
COPY .python-version .
RUN uv python install

EXPOSE 9834

# Dockerfile wizard set these
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Used by server manager to know if it is in Docker or not
ENV FPGA_DOCKER_SERVER="Yes this is the server"


COPY src/fpga_sim/shared__util.py src/fpga_sim/__init__.py ./fpga_sim
COPY server_materials .

# uv will respect the python version file and not make a venv
CMD ["uv", "run", "--no-project", "-m", "server__manager"]