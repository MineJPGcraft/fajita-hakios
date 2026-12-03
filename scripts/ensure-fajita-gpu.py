#!/usr/bin/env python3
"""Stage the opt-in fajita Adreno 630 driver into the prepared XNU tree.

The driver is the SDM845 Adreno 630 bring-up from the dipper tree, retargeted
for fajita: same SoC, same GPU (chip id 0x06030001), same register bases. Every
address in it was checked against fajita's own EDL device tree:

    GPUCC   0x05090000   /soc/qcom,gpucc@5090000,  /soc/qcom,gfxcc@5090000
    GMU     0x0506a000   /soc/qcom,gmu  kgsl_gmu_reg, 0x30000 long
    SMMU    0x05040000   /soc/arm,smmu-kgsl@5040000
    3D core 0x05000000   /soc/qcom,kgsl-3d0@5000000, kgsl_3d0_reg_memory

Nothing here runs without the driver's own boot-arg, which keeps this file
harmless on a tree that never passes it.
"""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("fajita_adreno.c", "fajita_a630_hw_init.inc")


def ensure_after(path: Path, anchor: str, line: str) -> None:
    """Add one build/declaration line after a unique prepared-tree anchor."""
    text = path.read_text()
    if line in text.splitlines():
        if text.splitlines().count(line) != 1:
            raise SystemExit(f"duplicate GPU integration in {path}")
        return
    matches = [old for old in text.splitlines() if old.startswith(anchor)]
    if len(matches) != 1:
        raise SystemExit(f"expected one prepared anchor {anchor!r} in {path}")
    path.write_text(text.replace(matches[0] + "\n", matches[0] + "\n" + line + "\n", 1))


def gate_other_phones(path: Path, function: str, own_arg: str) -> None:
    """Keep another phone's GPU driver from answering gpu=1 on this one."""
    text = path.read_text()
    # Idempotence keyed on what the guard actually is: the declaration plus the
    # comment, not the comment alone (a half-removed guard left one and not the
    # other, and the next run added a second copy).
    if "\tuint32_t own_last = 0;\n" in text and "Another phone's GPU" in text:
        return
    # Insert after the function's own declarations: a statement before them is
    # not C89/C99 the way these files are written, and the compiler here has no
    # patience for it.
    start = text.index(function + "(void)")
    # Each file declares its locals differently (mi8: last/only; redwood: a
    # static table then only/done/failed/keep), so take the first statement
    # after the declarations instead of naming one line: the first \n\tif (
    # or \n\tfor ( inside the body is a safe place to stand.
    body = text.index("{", start) + 1
    marks = [i for i in (text.find("\n\tif (", body), text.find("\n\tfor (", body), text.find("\n\tPE_parse", body)) if i > 0]
    if not marks:
        raise SystemExit(f"{path.name}: no statement to insert before in {function}")
    end_of_decls = min(marks) + 1
    guard_text = ("\t/* Another phone's GPU: on fajita, gpu=1 is fajita_adreno.c's alone.\n"
                  "\t * Running these steps here writes this phone's GPU block with the wrong\n"
                  "\t * addresses and loses the machine before XNU can report it. */\n"
                  f"\tif (PE_parse_boot_argn(\"gpu\", &only, sizeof(only)) && only\n"
                  f"\t    && !PE_parse_boot_argn({own_arg}, &own_last, sizeof(own_last))) {{\n"
                  "\t\treturn;\n\t}\n")
    guard_decl = "\tuint32_t own_last = 0;\n"
    path.write_text(text[:end_of_decls] + guard_decl + guard_text + text[end_of_decls:])


def report_gl_state(path: Path) -> None:
    """Make opengl_es() write its outcome to kern.fajita_gl."""
    if not path.exists():
        return
    text = path.read_text()
    if "kern.fajita_gl" in text:
        return
    anchors = [
        # before anything can return: proves libredwood.dylib reached backboardd
        ('\tconst char *name = getprogname();\n\tsize_t length = 0;\n',
         '\tconst char *name = getprogname();\n\tsize_t length = 0;\n'
         '\t{ int s = (name != NULL && strcmp(name, "backboardd") == 0) ? 4 : 0;\n'
         '\t  if (s) sysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s)); }\n'),
        ('\tif (!wanted) {\n\t\tsay("redwood: %s: CoreAnimation keeps its software renderer\\n", told ? "gl=0" : "no GPU to draw with");\n',
         '\tif (!wanted) {\n\t\t{ int s = 1; sysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s)); }\n'
         '\t\tsay("redwood: %s: CoreAnimation keeps its software renderer\\n", told ? "gl=0" : "no GPU to draw with");\n'),
        ('\tif ((library = dlopen(REDWOOD_GL, RTLD_NOW)) == NULL) {\n',
         '\tif ((library = dlopen(REDWOOD_GL, RTLD_NOW)) == NULL) {\n'
         '\t\t{ int s = 2; sysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s)); }\n'),
        # and the library being unreadable, which is a different answer from "no
        # service": 5 means the window server got this far but cannot see the file
        ('\tif (access(REDWOOD_GL, R_OK) != 0) {\n',
         '\tif (access(REDWOOD_GL, R_OK) != 0) {\n'
         '\t\t{ int s = 5; sysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s)); }\n'),
        ('\tgl_loaded = 1;\n',
         '\tgl_loaded = 1;\n'
         '\t{ int s = 3; sysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s)); }\n'),
    ]
    for old, new in anchors:
        if old in text:
            text = text.replace(old, new, 1)
        else:
            raise SystemExit(f"inject.c: anchor not found: {old[:60]!r}")
    path.write_text(text)
    print("inject.c reports the OpenGL ES outcome to kern.fajita_gl")


def report_inject_matches(xnu: Path) -> None:
    """Count how often kern.exec_inject actually inserts a library.

    The window server goes black for one silent reason among several, and
    "the library was never inserted" is the one that makes every later
    question moot: the constructor that decides the renderer never runs.
    A counter the GPU driver's bar can read separates that from everything
    else without needing the console.
    """
    path = xnu / "bsd/kern/kern_exec.c"
    if not path.exists() or "fajita_inject_hits" in path.read_text():
        return
    text = path.read_text()
    anchor = "static char exec_inject_conf[512];"
    if anchor not in text:
        raise SystemExit("kern_exec.c: exec_inject_conf is not where it was")
    text = text.replace(anchor,
                        "static char exec_inject_conf[512];\n"
                        "/* fajita: insertions, and whether backboardd was one of them. The window\n"
                        " * server going black has one cause that makes every later question moot --\n"
                        " * our library never got inside it -- and the console is gone by then. */\n"
                        "unsigned fajita_inject_hits;\n"
                        "unsigned fajita_inject_backboardd;\n"
                        "unsigned fajita_inject_namelen;", 1)
    old = "\tname = imgp->ip_ndp->ni_cnd.cn_nameptr;\n\tnamelen = imgp->ip_ndp->ni_cnd.cn_namelen;\n"
    new = ("\tname = imgp->ip_ndp->ni_cnd.cn_nameptr;\n\tnamelen = imgp->ip_ndp->ni_cnd.cn_namelen;\n"
           "\tfajita_inject_namelen = (unsigned)namelen;\n")
    assert old in text, "kern_exec.c: the name lines moved"
    text = text.replace(old, new, 1)
    old2 = "\t\t\t\tmatched = true;         /* this group names this program; its library is added once */\n"
    new2 = (old2
            + "\t\t\t\tfajita_inject_hits++;\n"
            + "\t\t\t\tif (namelen == 10 && strncmp(name, \"backboardd\", 10) == 0) {\n"
            + "\t\t\t\t\tfajita_inject_backboardd++;\n"
            + "\t\t\t\t}\n")
    assert old2 in text, "kern_exec.c: the match line moved"
    text = text.replace(old2, new2, 1)
    path.write_text(text)
    print("kern_exec.c counts the insertions")


def report_gl_renderer(userland: Path) -> None:
    """Encode which driver Mesa actually got into kern.fajita_gl.

    "the library loaded" and "Mesa drives the GPU" are different facts, and
    only the second draws anything: osmesa_create_gpu_screen() falls back to
    softpipe when drmOpenWithType(msm) fails. The renderer string says which
    happened, and it is only known once a context exists.
    """
    path = userland / "src/eagl.c"
    if not path.exists() or "kern.fajita_gl" in path.read_text():
        return
    text = path.read_text()
    old = '\tsay("redwood-gl: an OpenGL ES %lu context for CoreAnimation, by %s: %s; %s; shaders %s\\n", api, redwood_gl_library(),\n\t    (const char *)glGetString(GL_VERSION), (const char *)glGetString(GL_RENDERER),\n\t    (const char *)glGetString(GL_SHADING_LANGUAGE_VERSION));\n'
    assert old in text, 'eagl.c: the context log line moved'
    path.write_text(text.replace(old, old + '\t{\n\t\tconst char *r = (const char *)glGetString(GL_RENDERER);\n\t\tint s = 0;\n\n\t\tif (r == NULL) {\n\t\t\ts = 6;                      /* no renderer string at all */\n\t\t} else if (strstr(r, "FD") != NULL || strstr(r, "freedreno") != NULL || strstr(r, "Adreno") != NULL) {\n\t\t\ts = 7;                      /* Mesa drives the GPU */\n\t\t} else if (strstr(r, "softpipe") != NULL || strstr(r, "llvmpipe") != NULL) {\n\t\t\ts = 8;                      /* software rasterizer */\n\t\t} else {\n\t\t\ts = 9;                      /* something else */\n\t\t}\n\t\tsysctlbyname("kern.fajita_gl", NULL, NULL, &s, sizeof(s));\n\t}\n', 1))
    print('eagl.c reports which driver Mesa got')

def report_flips(xnu: Path) -> None:
    """Count the frames the window server hands to the framebuffer.

    Everything before this is settled: the library is inside backboardd, Mesa
    drives the Adreno, the core takes commands. What is left is whether a frame
    ever reaches IOMobileFramebuffer::show(), and whether it carries a layer.
    A frame that never arrives and one that arrives empty look identical on a
    black panel, so both are counted.
    """
    path = xnu / "iokit/Kernel/MiniIOMobileFramebuffer.cpp"
    if not path.exists() or "fajita_flip_count" in path.read_text():
        return
    text = path.read_text()
    old = "/* A swap's surfaces onto the panel, once the GPU is done with them. */\nvoid\nIOMobileFramebuffer::show"
    new = ("/* Counted here, read by the phone's GPU driver for its bar. */\n"
           "unsigned fajita_flip_count, fajita_flip_layered;\n\n"
           "/* A swap's surfaces onto the panel, once the GPU is done with them. */\nvoid\nIOMobileFramebuffer::show")
    assert old in text, "MiniIOMobileFramebuffer.cpp: show() moved"
    text = text.replace(old, new, 1)
    # inside the body, after the declarations
    old2 = "\tbool report;\n\n\tbool complete = true;\n"
    new2 = ("\tbool report;\n\n"
            "\t/* fajita: did a frame arrive, and did it name a surface at all */\n"
            "\tfajita_flip_count++;\n"
            "\tif (swapWord(swap, SWAP_SURFACE(0)) != 0) { fajita_flip_layered++; }\n\n"
            "\tbool complete = true;\n")
    assert old2 in text, "MiniIOMobileFramebuffer.cpp: the declarations moved"
    text = text.replace(old2, new2, 1)
    path.write_text(text)
    print("MiniIOMobileFramebuffer.cpp counts the frames")


def report_gl_draws(userland: Path) -> None:
    """Put the frame counters where the bar can read them."""
    path = userland / "src/eagl.c"
    if not path.exists() or "kern.fajita_draws" in path.read_text():
        return
    text = path.read_text()
    anchor = '\tif (e->frames == 30 || e->frames % 200 == 0) {\n\t\tsummary(e);\n\t}\n'
    assert anchor in text, 'eagl.c: the frame block moved'
    text = text.replace(anchor, anchor + '\t{\n\t\tint s[4];\n\n\t\ts[0] = (int) (e->frames > 0xffff ? 0xffff : e->frames);\n\t\ts[1] = (int) (e->draws > 0xffff ? 0xffff : e->draws);\n\t\ts[2] = (int) (e->triangles > 0xffffffffu ? (int) 0xffffffffu : (int) e->triangles);\n\t\ts[3] = (int) (e->clears > 0xffff ? 0xffff : e->clears);\n\t\tsysctlbyname("kern.fajita_draws", NULL, NULL, s, sizeof(s));\n\t}\n', 1)
    path.write_text(text)
    print("eagl.c reports its frame counters")

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--xnu", type=Path, required=True)
    ap.add_argument("--extra-files", type=Path, required=True)
    args = ap.parse_args()

    for name in FILES:
        staged = args.xnu / "bsd/dev" / name
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes((ROOT / "devices/fajita/gpu" / name).read_bytes())

    # The driver is built like the other phone's, but only its own boot-arg
    # makes it touch the GPU; it must be in the same list either way so that a
    # build carrying the flag has the code.
    ensure_after(args.xnu / "bsd/conf/files", "bsd/dev/mi8_adreno.c",
                 "bsd/dev/fajita_adreno.c\tstandard")

    # Without this call the driver is linked but never reached. It goes beside
    # the other bring-up initialisers, and returns at once unless fajitagpu=N.
    ensure_after(args.xnu / "bsd/dev/redwood_input.c", "\tmi8_adreno_init();",
                 "\tfajita_adreno_init();")

    # mi8_adreno_init() and redwood_adreno_init() both answer gpu=1, and both
    # then run 21 steps written for another phone: mi8's GPIO and regulator
    # numbers are the Mi 8's, redwood's are the SC7280's. On this machine gpu=1
    # must reach fajita_adreno_init() alone -- otherwise one of the others
    # writes the 6T's GPU block first and the machine is gone before XNU can
    # say a word, which is what "handoff: secondary core reached the entry
    # stub" followed by EDL was.
    gate_other_phones(args.xnu / "bsd/dev/mi8_adreno.c", "mi8_adreno_init", '"mi8gpu"')
    gate_other_phones(args.xnu / "bsd/dev/redwood_adreno.c", "redwood_adreno_init", '"adreno"')

    # Tell the kernel what the window server's library decided, so the bar at
    # the bottom of the panel can show it after the kernel log has stopped.
    report_gl_state(args.xnu.parents[1] / "userland/src/inject.c")
    report_inject_matches(args.xnu)
    report_gl_renderer(args.xnu.parents[1])
    report_flips(args.xnu)
    report_gl_draws(args.xnu.parents[1])
    ensure_after(args.xnu / "bsd/sys/redwood_input.h", "void mi8_adreno_init(void);",
                 "void fajita_adreno_init(void);          /* boot-arg fajitagpu=N: "
                 "the first N steps of waking the 6T's GPU (Adreno 630) */")

    print("fajita Adreno 630 driver staged; build list present")


if __name__ == "__main__":
    main()
