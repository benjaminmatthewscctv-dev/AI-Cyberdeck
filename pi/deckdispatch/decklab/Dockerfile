# decklab - the sealed lab image the deck dispatcher runs for reverse-engineering / pentest work.
# aarch64 (the VENTUNO Q). Kept lean: it lives on the board's small root disk, while engagement data
# (targets, loot, logs) lives on the SSD through a bind mount at /work. No network at runtime (phase 1).
FROM debian:trixie-slim

ENV DEBIAN_FRONTEND=noninteractive
# radare2 / rizin are not in Debian trixie; the kit here is binutils (objdump/readelf/nm) + gdb + capstone + pwntools,
# which covers static and dynamic RE. A fuller disassembler can be added later from upstream.
RUN apt-get update && apt-get install -y --no-install-recommends \
      binutils file xxd bsdextrautils \
      gdb strace ltrace \
      capstone-tool \
      binwalk foremost \
      upx-ucl \
      python3 python3-venv python3-pip \
      ca-certificates curl less vim-tiny procps \
  && rm -rf /var/lib/apt/lists/*

# RE python kit in its own venv (kept off the system python), on PATH for every shell.
RUN python3 -m venv /opt/re \
  && /opt/re/bin/pip install --no-cache-dir --upgrade pip \
  && /opt/re/bin/pip install --no-cache-dir pwntools capstone pyelftools ropgadget unicorn
ENV PATH=/opt/re/bin:$PATH

# gef on top of gdb (best-effort: the build has network, the lab will not).
RUN curl -fsSL https://raw.githubusercontent.com/hugsy/gef/main/gef.py -o /opt/gef.py \
  && echo "source /opt/gef.py" > /etc/gdb/gdbinit 2>/dev/null || true

# The venv must be on PATH for login shells too: lab_run uses `bash -lc`, which re-reads /etc/profile and would
# otherwise drop the ENV PATH and fall back to the system python (no pwntools).
RUN printf 'export PATH=/opt/re/bin:$PATH\n' > /etc/profile.d/zz-re.sh

# A fixed, unprivileged home so tools that want $HOME work when run as the deck user (--user 1000:1000).
RUN install -d -m 0777 /work /home/lab
ENV HOME=/home/lab
WORKDIR /work
LABEL deck.lab="1" deck.phase="1-airgapped"
CMD ["sleep", "infinity"]
