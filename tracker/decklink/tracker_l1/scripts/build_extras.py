# PlatformIO pre-script: the link secrets (made once, random), the core's linker dir for nrf52_common.ld, and a UF2 per env in release/
import os, secrets, subprocess, sys
Import("env")

proj = env.subst("$PROJECT_DIR")
sec = os.path.join(proj, "include", "secrets.h")
if not os.path.exists(sec):
    key = secrets.token_bytes(16)
    with open(sec, "w") as f:
        f.write("// DeckLink link secrets, made by the first build. Both Tracker L1s need the same values - build both from this folder,\n"
                "// or copy this file. Never commit it (.gitignore keeps it out).\n")
        f.write("#define LINK_NET 0x%04X\n" % secrets.randbelow(0xFFFE))
        f.write("#define LINK_KEY {%s}\n" % ", ".join("0x%02X" % b for b in key))
    print("decklink: made include/secrets.h (a new random link key)")

fw = env.PioPlatform().get_package_dir("framework-arduinoadafruitnrf52")
env.Append(LIBPATH=[os.path.join(fw, "cores", "nRF5", "linker")])


def make_uf2(source, target, env):
    out_dir = os.path.join(proj, "release"); os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "decklink-%s.uf2" % env["PIOENV"])
    subprocess.check_call([sys.executable, os.path.join(fw, "tools", "uf2conv", "uf2conv.py"), target[0].get_abspath(),
                           "-c", "-f", "0xADA52840", "-o", out])


env.AddPostAction("$BUILD_DIR/${PROGNAME}.hex", make_uf2)
