#!/usr/bin/env python3
"""python3 test-safenames.py: checks safenames.py against a real rsync.

Every case builds its own source and destination below a temporary folder and
runs the helper the way the plugin does. Most of them run the same job with
plain rsync as well, onto a disk that can store every name: the helper has to
leave the same files, delete the same ones and exit with the same code. The
cases with a symlink also keep a folder outside the destination and check that
it comes back untouched.

RSYNC=/path/to/rsync tests another version.
"""
import concurrent.futures
import errno
import importlib.util
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "safenames.py")
RSYNC = os.environ.get("RSYNC", "rsync")

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("safenames", HELPER)
sn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sn)

# Runs the helper with something in it changed
CHANGED = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("safenames", sys.argv.pop(1))
sn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sn)
exec(sys.argv.pop(1))
sys.exit(sn.main())
"""
CASELESS = "sn.ignores_case = lambda path: True"    # as if the destination were a drive that ignores case

cases = []


def case(fn):
    cases.append(fn)
    return fn


# ---- tools

def lay(root, files):
    """Creates {path: text}. A path that ends in "/" is a folder, a text that
    starts with "->" makes a symlink. The files get one time: with the clock's,
    two of them could be a second apart, and rsync would call that a change."""
    now = time.time()
    for path, text in files.items():
        path = os.path.join(root, path)
        if path.endswith("/"):
            os.makedirs(path, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if text.startswith("->"):
            os.symlink(text[2:], path)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            os.utime(path, (now, now))


def held(top):
    """The same the other way round: what is below `top`."""
    found = {}
    for path, dirs, files in os.walk(top):
        for name in dirs + files:
            full = os.path.join(path, name)
            rel = os.path.relpath(full, top)
            if os.path.islink(full):
                found[rel] = "->" + os.readlink(full)
            elif os.path.isdir(full):
                found[rel + "/"] = ""
            else:
                with open(full, encoding="utf-8") as f:
                    found[rel] = f.read()
    return found


def names(top):
    return {path.rstrip("/") for path in held(top)}


def run(root, direction, *args, rsync=RSYNC, change=None, within=()):
    tmp = os.path.join(root, "tmp")
    os.makedirs(tmp, exist_ok=True)
    helper = ["-I", "-B", "-c", CHANGED, HELPER, change] if change else ["-I", "-B", HELPER]
    proc = subprocess.run(list(within) + [sys.executable] + helper + [direction, rsync] + list(args), cwd=root,
                          env=dict(os.environ, TMPDIR=tmp), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    code, out, err = proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")
    assert "Traceback" not in err, err
    assert os.listdir(tmp) == [], "temporary files are left: %s" % os.listdir(tmp)
    return code, out, err


def deletions(out):
    return sorted(line[12:] for line in out.splitlines() if line.startswith("*deleting"))


STAYS = "cannot delete non-empty directory: "


def said(out, there=sn.to_safe):
    """What was copied, created and deleted, without the times of folders, and
    which folders had to stay. What rsync deletes itself it calls by the name on
    the drive."""
    lines = [re.sub(r" +", " ", line, count=1) for line in out.splitlines() if re.match(r"\*deleting|[<>ch][fdLDS]", line)]
    lines += {line for line in out.splitlines() if line.startswith(STAYS)}     # rsync may say it twice

    def on_drive(line):
        head = next((h for h in ("*deleting ", STAYS) if line.startswith(h)), None)
        return head + "/".join(map(there, line[len(head):].split("/"))) if head else line
    return sorted(map(on_drive, lines))


def same(got, wanted, what):
    if got != wanted:
        if isinstance(got, dict):
            got, wanted = set(got.items()), set(wanted.items())
        if isinstance(got, (list, set)):
            raise AssertionError("%s\n       too much: %s\n       missing:  %s" % (
                what, sorted(x for x in got if x not in wanted), sorted(x for x in wanted if x not in got)))
        raise AssertionError("%s: %r, expected %r" % (what, got, wanted))


def as_rsync(root, opts, files, direction="to", src="src/", runs=1, change=None):
    """Runs a job with plain rsync and with the helper. `files` is written with
    the names of the source on both sides; the helper finds them renamed on the
    destination. `change` alters both sides before the second run."""
    there = sn.to_safe if direction == "to" else sn.to_unix
    ref, new = os.path.join(root, "ref"), os.path.join(root, "new")

    def mapped(path):
        head, _, rest = path.partition("/")
        return head + "/" + "/".join(map(there, rest.split("/"))) if head in ("dst", "bk") else path
    for side in (ref, new):
        os.makedirs(os.path.join(side, "dst"))
    lay(ref, files)
    lay(new, {mapped(path): text for path, text in files.items()})
    for turn in range(runs):
        if turn and change:
            change(ref, lambda name: name)
            change(new, there)
        plain = subprocess.run([RSYNC] + opts + ["-i", "--", src, "dst/"], cwd=ref, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        code, out, err = run(new, direction, *opts, "-i", "--", src, "dst/")
        shutil.rmtree(os.path.join(new, "tmp"))
        same(held(new), {mapped(path): text for path, text in held(ref).items()}, "other files than with rsync (%s)" % err.strip())
        same(said(out, there), said(plain.stdout.decode("utf-8", "replace"), there), "other output than rsync's")
        same(code, plain.returncode, "exit code (%s)" % err.strip())
    return code, out, err


def outside(root):
    """A folder outside the destination, with names the helper would delete."""
    lay(root, {"outside/secret：notes.txt": "victim", "outside/dir：x/in.txt": "victim"})
    return held(os.path.join(root, "outside"))


def wrapper(root, script):
    """An rsync that does something more after a run that writes."""
    path = os.path.join(root, "rsync-wrapper")
    lay(root, {"rsync-wrapper": '#!/bin/sh\n"%s" "$@"\nstatus=$?\ncase " $* " in *" --dry-run "*|*" --list-only "*) ;; *)\n%s\n;; esac\n'
                                'exit $status\n' % (shutil.which(RSYNC), script)})
    os.chmod(path, 0o755)
    return path


# ---- names

@case
def names_come_back_as_they_were(root):
    for name in ("a:b", "what?", "<x>", 'say "hi"', "*", "a|b", "back\\slash", "tab\there", "line\nbreak", "end.", "dots...", "end ", ". .", "plain"):
        safe = sn.to_safe(name)
        assert not re.search(r'[:?<>"*|\\\x01-\x1f]|[. ]$', safe), "%r is still unsafe: %r" % (name, safe)
        same(sn.to_unix(safe), name, "the way back")


@case
def every_unsafe_name_is_copied_once(root):
    """A name with a backslash used to be written a second time as it is."""
    files = {"src/Docs/" + name: name for name in ("a:b", "what?", "back\\slash", "tab\there", "line\nbreak", "end.", "end ", "plain")}
    as_rsync(root, ["-a"], files)


@case
def an_arrow_in_the_name_of_a_symlink(root):
    """rsync lists a symlink as "name -> target"."""
    as_rsync(root, ["-a"], {"src/x -> y": "->target", "src/a:b -> c": "->x -> y"})


@case
def two_names_that_become_one(root):
    lay(root, {"src/a:b": "real", "src/a：b": "look-alike", "dst/": ""})
    code, out, err = run(root, "to", "-a", "-i", "--", "src/", "dst/")
    same(held(root + "/dst"), {"a：b": "look-alike"}, "the destination")
    assert "get the same name" in err, err
    same(code, 23, "a file was skipped, exit code")


@case
def names_that_would_lead_out_of_the_folder(root):
    """A drive can hold "．．"; its real name would be "..". """
    lay(root, {"src/．．/evil.txt": "x", "src/Docs/．/evil.txt": "x", "src/ok：1": "x", "dst/keep.txt": "mine", "keep.txt": "mine"})
    code, out, err = run(root, "from", "-a", "--delete", "-i", "--exclude=keep.txt", "--", "src/", "dst/")
    same(held(root + "/dst"), {"keep.txt": "mine", "ok:1": "x", "Docs/": ""}, "the destination")
    assert os.path.exists(root + "/keep.txt") and not os.path.exists(root + "/evil.txt"), "something happened above the destination"
    assert "leads out of its folder" in err, err
    same(code, 23, "exit code")


UP = "．．/" * 5                    # from a folder on the destination, laid out, to the folder of the test
# What is up there, and what must not get there
AROUND = {"tmp/": "", "victim.txt": "mine", "home/notes.txt": "mine", "src/a.txt": "x"}
WAYS_OUT = {
    "a name that is there": {"dst/Old/%svictim.txt" % UP: "z"},
    "a name that is not": {"dst/Old/%splanted.txt" % UP: "z", "dst/Old/%splanted/" % UP: ""},
    "down again": {"dst/Old/%shome/notes.txt" % UP: "z"},
    "with one dot of each kind": {"dst/Old/%svictim.txt" % UP.replace("．．", ".．"): "z"},
    "by way of the folder itself": {"dst/Old/．/%svictim.txt" % UP: "z"},
    "from a renamed folder": {"dst/Old：1/%svictim.txt" % UP: "z"},
    "from a folder in the way": {"dst/a.txt/%svictim.txt" % UP: "z"},
    "a list of what to ignore": {"dst/Old/%s.cvsignore" % UP: "*.o"},
}


def around(root):
    return {path: text for path, text in held(root).items() if not path.startswith("dst/")}


@case
def leftovers_that_would_lead_out_of_the_folder(root):
    """The same names on the destination. Laid out for rsync to judge, what was
    in "．．" came to lie above the temporary folder, dry run or not, and emptied
    the file that was there."""
    for number, (way, files) in enumerate(WAYS_OUT.items()):
        for flags in (["--delete", "-n"], ["--force", "-n"], ["--delete", "-n", "-C"], ["--delete"], ["--force"], ["--delete-after", "-C"]):
            here = "%s/%d%s" % (root, number, "".join(flags))
            lay(here, dict(AROUND, **files))
            lay(here, {"dst/Old/plain.txt": "old", "dst/gone：1.txt": "old"})
            before, there = around(here), held(here + "/dst")
            code, out, err = run(here, "to", "-rt", *flags, "-i", "--", "src/", "dst/")
            what = "%s, %s" % (way, " ".join(flags))
            same(around(here), before, "outside of the destination (%s)" % what)
            left = held(here + "/dst")
            if "-n" in flags:
                same(left, there, "a dry run changed something (%s)" % what)
            same({path: left.get(path) for path in there if "．" in path}, {path: there[path] for path in there if "．" in path}, "what has such a name (%s)" % what)
            if flags[0] != "--force" or "a.txt" in "".join(files):
                assert "leads out of its folder" in err, "%s: %r" % (what, err)
                same(code, 23, "exit code (%s)" % what)
            if flags[0] != "--force":              # the others go as ever
                same([line for line in deletions(out) if line in ("gone:1.txt", "Old/plain.txt")], ["Old/plain.txt", "gone:1.txt"], "deleted (%s)" % what)


@case
def a_leftover_that_is_called_dots(root):
    """Right in a folder both sides have. As a file it kept every leftover from
    being judged, now only itself."""
    for number, name in enumerate(("．", "．．", ".．")):
        here = "%s/%d" % (root, number)
        lay(here, {"src/Docs/a": "x", "src/no: te/a": "x", "dst/Docs/a": "x", "dst/%s" % name: "mine", "dst/Docs/%s/in.txt" % name: "mine",
                   "dst/no： te/%s" % name: "mine", "dst/Docs/gone：1": "old", "dst/no： te/gone": "old"})
        code, out, err = run(here, "to", "-rt", "--delete", "-i", "--", "src/", "dst/")
        same(deletions(out), ["Docs/gone:1", "no: te/gone"], "deleted")
        same({path for path in names(here + "/dst") if "．" in path}, {name, "Docs/" + name, "Docs/%s/in.txt" % name, "no： te/" + name}, "kept")
        same((code, err.count("leads out of its folder")), (23, 3), "exit code and what is said (%s)" % err)


@case
def nothing_is_laid_out_elsewhere(root):
    """Even if such a name got that far: what is made for rsync to judge is made
    in the temporary folder or not at all."""
    let_through = """
def leftover(self, parent, there, is_dir):
    return sn.Entry(there, sn.os.path.join(parent, self.unrename(sn.os.path.basename(there))), is_dir)
assert sn.Job.leftover
sn.Job.leftover = leftover
"""
    for number, (way, files) in enumerate(WAYS_OUT.items()):
        for flags in (["--delete", "-C"], ["--force", "-C"]):
            here = "%s/%d%s" % (root, number, flags[0])
            lay(here, dict(AROUND, **files))
            before = held(here)
            code, out, err = run(here, "to", "-rt", *flags, "-n", "-i", "--", "src/", "dst/", change=let_through)
            same(held(here), before, "a dry run changed something (%s)" % way)
            if flags[0] == "--delete" or "a.txt" in "".join(files):
                assert "could not check" in err and "leads out of the folder" in err, err
                same(code, 23, "exit code")


# ---- on a drive that ignores case

@case
def letters_are_compared_one_by_one(root):
    same(sn.fold("Ärger.TXT"), sn.fold("ärger.txt"), "the same name to such a drive")
    assert sn.fold("Straße.jpg") != sn.fold("Strasse.jpg"), "“ß” is not “ss”"


@case
def a_change_of_case_does_not_delete_the_file(root):
    """rsync would delete "Notes： 1.txt": the source has "notes: 1.txt". On FAT
    that is the file the copy went into."""
    lay(root, {"src/notes: 1.txt": "x", "src/plain.txt": "x", "dst/Notes： 1.txt": "x", "dst/Plain.txt": "x", "dst/Gone： 2.txt": "x"})
    code, out, err = run(root, "to", "-rt", "--delete", "-i", "--", "src/", "dst/", change=CASELESS)
    same(deletions(out), ["Gone: 2.txt"], "deleted")
    assert {"Notes： 1.txt", "Plain.txt"} <= names(root + "/dst"), names(root + "/dst")
    same(code, 0, "exit code (%s)" % err)


@case
def a_drive_is_asked_whether_it_ignores_case(root):
    lay(root, {"drive/Folder/": ""})
    table, drive, exists = sn.mount_table, os.path.realpath(root + "/drive"), os.path.lexists
    try:
        os.path.lexists = lambda path: exists(path) or exists(os.path.join(os.path.dirname(path), os.path.basename(path).swapcase()))
        same(sn.ignores_case(drive), True, "a name that is found but not listed")
        os.path.lexists = exists
        for kind, wanted in (("ext4", False), ("exfat", True), ("fuseblk", True)):
            sn.mount_table = lambda: {"/": "ext4", drive: kind}
            same(sn.ignores_case(drive + "/Folder"), False, "an empty folder, answered by the one above")
            same(sn.ignores_case(drive + "/Folder/not/there"), False, "a folder that is still missing")
            os.rmdir(drive + "/Folder")
            same(sn.ignores_case(drive), wanted, "an empty drive with " + kind)
            os.mkdir(drive + "/Folder")
    finally:
        sn.mount_table, os.path.lexists = table, exists


@case
def moving_two_files_that_differ_in_case(root):
    """The second one would replace the first on the drive, and both would be
    gone from the source."""
    lay(root, {"src/IMG_1.JPG": "first", "src/img_1.jpg": "second", "src/N: 1": "first", "src/n: 1": "second", "dst/": ""})
    code, out, err = run(root, "to", "-rt", "--remove-source-files", "-i", "--", "src/", "dst/", change=CASELESS)
    kept = list(held(root + "/src").values()) + list(held(root + "/dst").values())
    same(sorted(kept), ["first", "first", "second", "second"], "what is left of both files")
    same(len(held(root + "/src")), 2, "files that stay in the source")
    assert "differ only in case" in err, err
    same(code, 23, "exit code")


# ---- what is copied

@case
def a_path_in_a_filter_reaches_into_renamed_folders(root):
    """Every renamed folder has its own pass, which used to read "/cache/" and
    "Work: 2024/private/" from where it starts."""
    as_rsync(root, ["-a", "--exclude=Work: 2024/private/", "--exclude=/cache/", "--exclude=/no: te.txt"], {
        "src/Work: 2024/private/key.txt": "secret", "src/Work: 2024/doc.txt": "x", "src/Work: 2024/cache/important.txt": "x",
        "src/cache/junk": "x", "src/no: te.txt": "x", "src/sub/no: te.txt": "x"})


@case
def rules_that_include(root):
    as_rsync(root, ["-a", "--include=*/", "--include=*.txt", "--exclude=*"], {
        "src/a: 1/b: 2/c.txt": "x", "src/a: 1/b: 2/c.log": "x", "src/a: 1/d.txt": "x", "src/e: 3.log": "x"})


@case
def a_clear_rule_only_clears_the_job_s_rules(root):
    """It used to wipe the rules of the helper as well: "a:b.txt" was written as
    it is, and its renamed copy deleted."""
    for number, clear in enumerate(("--filter=clear", "--filter=!", "--exclude=!")):
        as_rsync(root + "/%d" % number, ["-a", "--delete", "--exclude=a*", clear, "--exclude=*.tmp"],
                 {"src/a:b.txt": "x", "src/c.tmp": "x", "dst/a:b.txt": "x"})


@case
def rules_from_files(root):
    """--from0 only counts for the files after it."""
    lay(root, {"one": "*.log\n!\nb: 1/\n*.tmp", "two": "c: 2\0d*"})
    as_rsync(root, ["-a", "--exclude-from=%s/one" % root, "--from0", "--exclude-from=%s/two" % root], {
        "src/x.log": "x", "src/b: 1/in": "x", "src/c: 2": "x", "src/d1": "x", "src/e.tmp": "x", "src/f: 3": "x"})


@case
def a_followed_symlink(root):
    as_rsync(root, ["-a", "--copy-links"], {
        "other/a: b.txt": "x", "other/plain.txt": "x", "src/link": "->../other", "src/li: nk": "->../other", "src/fi: le": "->../other/plain.txt"})


@case
def a_folder_with_nothing_but_unsafe_names(root):
    """With --prune-empty-dirs the first run leaves it out, and the pass for the
    file ended the job with exit 3."""
    as_rsync(root, ["-a", "-m", "--delete"], {
        "src/Docs/a:b.txt": "x", "src/empty/": "", "src/em: pty/": "", "src/z.txt": "x", "src/z: 2.txt": "x", "dst/Docs/old: 1": "x"}, runs=2)


@case
def an_empty_folder_is_left_out(root):
    """The rules that keep --delete away from something on the destination also
    kept rsync from leaving an empty folder of that name out."""
    as_rsync(root + "/1", ["-a", "-m", "--delete"], {"src/b/f：w/": "", "src/[x]/e．/": "", "src/z.txt": "x"}, runs=2)
    as_rsync(root + "/2", ["-a", "-m", "--delete"], {"src/b/f：w/": "", "src/z.txt": "x", "dst/b/f：w/": ""}, runs=2)
    as_rsync(root + "/3", ["-a", "-m", "--delete", "--filter=P *.log"], {"src/c/": "", "src/z.txt": "x", "dst/c/keep:y.log": "x"}, runs=2)


@case
def folders_that_have_to_stay_are_named(root):
    """The popup counts them and doesn't call the run a success then."""
    files = {"src/z.txt": "x", "dst/plain/keep.log": "x", "dst/c/d/keep:y.log": "x", "dst/e/keep:y.log": "x", "dst/e/f/gone": "x",
             "dst/e/g: 1/keep.log": "x", "dst/h: 2/keep.log": "x", "dst/h: 2/i/gone": "x", "dst/own: 3/keep.log": "x"}
    for i, when in enumerate(("--delete", "--delete-after", "--delete-delay", "--delete-before")):
        as_rsync("%s/%d" % (root, i), ["-a", when, "--filter=P *.log", "--filter=P /own*"], files, runs=2)
    # not by --delete, but because a file should take the place of the folder
    as_rsync(root + "/way", ["-a"], {"src/a: 1/sub/b": "x", "src/b": "x", "dst/a: 1/sub/b/in": "x"})


@case
def without_recursion_folders_stay_empty(root):
    as_rsync(root, ["-d", "--delete"], {"src/a:b/in": "x", "src/plain/in": "x", "dst/old: 1": "x", "dst/plain/old: 2": "x"})


@case
def a_source_without_a_slash(root):
    as_rsync(root, ["-a", "--delete", "--exclude=*.log"], {
        "src/pro:ject/normal.txt": "x", "dst/pro:ject/gone:x.txt": "x", "dst/pro:ject/keep:y.log": "x", "dst/other: 1": "not from this job"},
        src="src/pro:ject")


@case
def links_out_of_the_source(root):
    files = {"other/x": "x", "src/a: 1/in": "->plain", "src/a: 1/out": "->../../other/x", "src/ou: t": "->../other/x", "src/i: n": "->a"}
    as_rsync(root + "/1", ["-a", "--safe-links"], files)
    as_rsync(root + "/2", ["-a", "--copy-unsafe-links"], files)


@case
def options_that_do_not_fit_are_refused(root):
    """They can be typed into "Extra arguments"."""
    lay(root, {"src/a:b": "x", "src/list": "a:b", "dst/old：1": "x"})
    for option in ("--files-from=src/list", "-R", "--link-dest=/tmp", "--iconv=utf-8", "--only-write-batch=b", "-avR", "--list-only"):
        code, out, err = run(root, "to", "-a", "--delete", option, "--", "src/", "dst/")
        same(code, 1, "%s: exit code" % option)
        assert "can't be combined with safe names" in err, err
        same(names(root + "/dst"), {"old：1"}, "%s: the destination" % option)


@case
def a_job_rsync_refuses_deletes_nothing(root):
    lay(root, {"src/a:b": "x", "dst/old：1": "x"})
    code, out, err = run(root, "to", "-a", "--delete", "--no-such-option", "--", "src/", "dst/")
    assert code not in (0, 23, 24, 25), "exit %d" % code
    same(names(root + "/dst"), {"old：1"}, "the destination")


@case
def an_rsync_that_is_killed_ends_the_run(root):
    """As the kernel does it when the memory runs out."""
    lay(root, {"src/a:b": "x", "src/c": "x"})
    code, out, err = run(root, "to", "-a", "--", "src/", "dst/", rsync=wrapper(root, "kill -9 $$"))
    same((code, names(root + "/dst")), (137, {"c"}), "exit code and destination")


# ---- what is deleted

LEFTOVERS = {"src/Docs/normal.txt": "x", "dst/Docs/normal.txt": "x", "dst/Docs/gone:file.txt": "old",
             "dst/Docs/gone:dir/in.txt": "old", "dst/Docs/keep:it.log": "old"}


@case
def leftovers_are_deleted(root):
    code, out, err = as_rsync(root, ["-a", "--delete"], LEFTOVERS)
    same(deletions(out), ["Docs/gone:dir/", "Docs/gone:dir/in.txt", "Docs/gone:file.txt", "Docs/keep:it.log"], "deleted")


@case
def a_destination_without_a_slash_is_cleaned_too(root):
    lay(root, {"src/Docs/normal.txt": "x", "dst/Docs/gone：file.txt": "old"})
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst")
    same(deletions(out), ["Docs/gone:file.txt"], "deleted")
    same(code, 0, "exit code (%s)" % err)


@case
def filters_keep_what_they_exclude(root):
    """Even when the source is gone, and inside a folder that left the source."""
    files = dict(LEFTOVERS, **{"dst/gone:folder/keep.log": "mine", "dst/gone:folder/old.txt": "old", "dst/my: notes.txt": "mine"})
    code, out, err = as_rsync(root, ["-a", "--delete", "--exclude=*.log", "--exclude=my: notes.txt"], files)
    same(deletions(out), ["Docs/gone:dir/", "Docs/gone:dir/in.txt", "Docs/gone:file.txt", "gone:folder/old.txt"], "deleted")


@case
def delete_excluded_removes_them(root):
    as_rsync(root, ["-a", "--delete", "--delete-excluded", "--exclude=*.log"], LEFTOVERS)


@case
def protect_rules_count(root):
    as_rsync(root + "/1", ["-a", "--delete", "--filter=protect keep*"], LEFTOVERS)
    # A rule may also use the name the drive shows
    lay(root, {"src/a": "x", "dst/mine：1": "x", "dst/old：1": "x"})
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--filter=P mine：1", "--", "src/", "dst/")
    same(deletions(out), ["old:1"], "deleted")


@case
def rules_in_the_folders_themselves(root):
    """What they protect can't be known here, so nothing renamed is deleted."""
    lay(root, {"src/Docs/a": "x", "src/Docs/.rules": "P *.log", "dst/Docs/old：1": "x", "dst/Docs/old：2.log": "x"})
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--filter=dir-merge .rules", "--", "src/", "dst/")
    same(deletions(out), [], "deleted")
    assert "are kept" in err, err
    same(code, 23, "exit code")


@case
def lists_of_what_to_ignore_count_in_renamed_folders(root):
    """--cvs-exclude reads a .cvsignore in every folder. As one of the files in
    the folder it was laid out a second time, empty, and protected nothing."""
    opts = ["-rlt", "-C", "--delete"]
    kept = {"/x.keep": "mine", "/y: 1.keep": "mine", "/in: 1/deep.keep": "old", "/z": "old"}
    for number, (there, files) in enumerate((
            ("gone: 1", {}),                       # has left the source
            ("Docs: 1", {"src/Docs: 1/a": "x"}),   # both sides have it
            ("gone/in: 1", {}),                    # in a folder rsync deletes itself
            ("Docs/in: 1", {"src/Docs/a": "x"}))):
        files = dict(files, **{"src/a": "x", "rules": "*.keep"}, **{"dst/" + there + path: text for path, text in kept.items()})
        for kind, rules in (("file", "*.keep"), ("link", "->" + "../" * (there.count("/") + 2) + "rules")):
            for more in ([], ["-n"]):
                as_rsync("%s/%d%s%s" % (root, number, kind, "".join(more)), opts + more, dict(files, **{"dst/" + there + "/.cvsignore": rules}))


@case
def a_list_of_what_to_ignore_that_comes_with_the_run(root):
    """rsync reads these lists before it copies a folder, but with --delete-after
    when everything is there. What the new list protects has to stay then."""
    files = {"src/a": "x", "src/.cvsignore": "*.keep", "src/Docs: 1/.cvsignore": "*.keep", "src/Docs: 1/a": "x",
             "dst/y: 1.keep": "mine", "dst/z: 1": "old", "dst/gone: 1/x.keep": "old", "dst/gone: 1.keep/z": "mine",
             "dst/Docs: 1/x.keep": "mine", "dst/Docs: 1/y: 1.keep": "mine", "dst/Docs: 1/z": "old"}
    for how in ("--delete", "--delete-before", "--delete-delay", "--delete-after"):
        for more in ([], ["-n"], ["--remove-source-files"]):
            as_rsync("%s/%s%s" % (root, how, "".join(more)), ["-rlt", "-C", how] + more, files)
    # What the list from before protects isn't deleted either
    here = root + "/both"
    lay(here, {"src/list": "*.new", "dst/list": "*.before", "dst/gone：1/.cvsignore": "->../list",
               "dst/gone：1/a.before": "mine", "dst/gone：1/b.new": "mine", "dst/gone：1/c": "old"})
    code, out, err = run(here, "to", "-rlt", "-C", "--delete-after", "-i", "--", "src/", "dst/")
    same(sorted(os.listdir(here + "/dst/gone：1")), ["a.before", "b.new"], "what stays")
    same(code, 0, "exit code (%s)" % err.strip())


@case
def lists_of_what_to_ignore_that_cant_be_laid_out(root):
    """Two folders that come down to one can't have a list each, and a very long
    one isn't copied. Without all the rules nothing renamed is deleted."""
    two = {"dst/a:b/.cvsignore": "*.one", "dst/a：b/.cvsignore": "*.two", "dst/a：b/x.one": "old", "dst/a：b/x.two": "mine", "dst/c：d": "old"}
    long = {"dst/a：b/.cvsignore": "\n" * (1 << 20) + "*.keep", "dst/a：b/x.keep": "mine", "dst/c：d": "old"}
    for number, (files, problem) in enumerate(((two, "two names come down to one"), (long, "is too long"))):
        here = "%s/%d" % (root, number)
        lay(here, dict(files, **{"src/a": "x"}))
        code, out, err = run(here, "to", "-rt", "-C", "--delete", "-i", "--", "src/", "dst/")
        same({path: text for path, text in held(here + "/dst").items() if "：" in path and not path.endswith("/")},
             {path[4:]: text for path, text in files.items() if "：" in path}, "what is renamed on the destination")
        assert "could not check" in err and problem in err, err
        same(code, 23, "exit code")
    # One that is only there when --delete-after looks
    here = root + "/late"
    lay(here, {"src/a": "x", "dst/c：d": "mine"})
    grown = wrapper(here, "head -c 1048577 /dev/zero > dst/.cvsignore")
    code, out, err = run(here, "to", "-rt", "-C", "--delete-after", "-i", "--", "src/", "dst/", rsync=grown)
    same(held(here + "/dst").get("c：d"), "mine", "what is renamed on the destination")
    assert "could not check" in err and "is too long" in err, err
    same(code, 23, "exit code")


@case
def an_unreadable_source_folder_deletes_nothing(root):
    """What can't be read looks as if it were gone. rsync deletes nothing then."""
    if os.geteuid() == 0:
        return                                 # root reads it anyway
    lay(root, {"src/Docs/a:b.txt": "x", "src/Docs/plain.txt": "x", "src/Old/x": "x", "dst/Docs/a：b.txt": "x", "dst/Docs/plain.txt": "x",
               "dst/Old/gone：1": "x", "dst/Old/gone": "x"})
    before = held(root + "/dst")
    os.chmod(root + "/src/Docs", 0)
    try:
        for more in ([], ["--delete-after"], ["-q"]):
            code, out, err = run(root, "to", "-rlt", "--delete", "-i", *more, "--", "src/", "dst/")
            same({k: v for k, v in held(root + "/dst").items() if k != "Old/x"}, before, "the destination")
            same(code, 23, "exit code")
    finally:
        os.chmod(root + "/src/Docs", 0o755)


@case
def a_missing_source_deletes_nothing(root):
    lay(root, {"dst/a：b.txt": "x", "dst/c": "x"})
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst/")
    same(names(root + "/dst"), {"a：b.txt", "c"}, "the destination")
    same(code, 23, "exit code")


@case
def risked_junk_goes_with_a_gone_folder(root):
    """Easy's "Skip system junk files" lets the destination lose .DS_Store and
    ._* files ("risk" in front of "exclude"), whatever name they have there."""
    as_rsync(root, ["-a", "--delete", "--filter=risk ._*", "--filter=risk .DS_Store", "--exclude=._*", "--exclude=.DS_Store"], {
        "src/Docs/a": "x", "dst/Docs/a": "x", "dst/Archive/2019/Report -> Final.pdf": "old", "dst/Archive/2019/._Report -> Final.pdf": "old",
        "dst/Archive/2019/.DS_Store": "old", "dst/Archive/Notes 2019:2020/inner:x.jpg": "old", "dst/Archive/Notes 2019:2020/photo.jpg": "old"})


@case
def an_excluded_file_holds_a_gone_folder(root):
    as_rsync(root, ["-a", "--delete", "--exclude=*.log"], {
        "src/Docs/a": "x", "dst/Archive/2019/Report -> Final.pdf": "old", "dst/Archive/2019/notes.log": "mine", "dst/Archive/Old/a: b": "old"})


@case
def a_gone_folder_inside_a_renamed_folder(root):
    as_rsync(root, ["-a", "--delete"], {"src/Docs/pro:ject/keep.txt": "x", "dst/Docs/pro:ject/keep.txt": "x", "dst/Docs/pro:ject/old/x:y.txt": "old"})


@case
def one_limit_for_all_deletions(root):
    """--max-delete used to count anew in every pass."""
    files = {"src/a": "x"}
    for folder in "123":
        files.update({"src/F%s: x/keep" % folder: "x", "dst/F%s: x/keep" % folder: "x"})
        files.update({"dst/F%s: x/%s" % (folder, name): "x" for name in ("1", "2: x", "3")})
    for number, limit in enumerate((["--max-delete=2"], ["--max-delete", "2"], ["--max-delete=0"])):
        top = root + "/%d" % number
        lay(top, {"/".join(map(sn.to_safe, path.split("/"))) if path.startswith("dst") else path: text for path, text in files.items()})
        code, out, err = run(top, "to", "-a", "--delete", "-i", *limit, "--", "src/", "dst/")
        same(len(deletions(out)), int(re.sub(r"\D", "", limit[-1])), "%s: deletions" % limit)
        same(len(held(top + "/dst")), 15 - len(deletions(out)) + 1, "%s: entries left" % limit)
        same(code, 25, "exit code")


@case
def a_dry_run_says_what_a_real_run_does(root):
    files = dict(LEFTOVERS, **{"src/ne: w/a": "x", "src/ne: w/b: c": "x", "dst/Arch: 1/plain/x: y": "old", "src/pla: ce": "x", "dst/pla: ce/in: 1": "old"})
    lay(root, {path: text for path, text in files.items() if path.startswith("src")})
    lay(root, {"/".join(map(sn.to_safe, path.split("/"))): text for path, text in files.items() if path.startswith("dst")})
    before = held(root + "/dst")
    for opts in (["-a", "--delete", "--dry-run"], ["-an", "--delete"]):
        code, promised, err = run(root, "to", *opts, "-i", "--", "src/", "dst/")
        same(held(root + "/dst"), before, "a dry run changed something")
        same(code, 0, "exit code (%s)" % err)
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst/")
    same(said(promised), said(out), "the dry run announced something else")


@case
def renamed_files_of_the_source_stay(root):
    """A second run neither deletes nor copies them again."""
    lay(root, {"src/Docs/a:b.txt": "x", "src/no: te/c.txt": "x", "dst/": ""})
    os.utime(root + "/src/Docs", (1000000000, 1000000000))
    run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst/")
    same(int(os.stat(root + "/dst/Docs").st_mtime), 1000000000, "the time of the folder")
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst/")
    same((code, out, err), (0, "", ""), "the second run")


# ---- something else has the place

@case
def a_folder_where_a_file_goes(root):
    """The file used to end up inside the folder, as "a：b/a:b"."""
    files = {"src/a:b": "x", "dst/a:b/old: 1": "old", "dst/a:b/old": "old"}
    as_rsync(root + "/1", ["-a", "--delete"], files)
    as_rsync(root + "/2", ["-a", "--force"], files)
    as_rsync(root + "/3", ["-a", "--delete", "--ignore-existing"], files)
    # A rule for the folder itself doesn't keep it from making way
    as_rsync(root + "/4", ["-a", "--delete", "--filter=P a:b"], files)
    lay(root, {"/".join(map(sn.to_safe, path.split("/"))) if path.startswith("dst") else path: text for path, text in files.items()})
    before = held(root + "/dst")
    code, out, err = run(root, "to", "-a", "-i", "--", "src/", "dst/")
    same(held(root + "/dst"), before, "nothing allows to delete the folder, but the destination")
    same(code, 23, "exit code")


@case
def a_file_where_a_folder_goes(root):
    as_rsync(root, ["-a"], {"src/a:b/in: 1": "x", "dst/a:b": "old"})


# ---- safety copies

@case
def safety_copies_keep_their_place(root):
    """Files of the same name from two renamed folders used to replace each
    other in the safety copy, and renamed leftovers went without one."""
    def change(side, there):
        lay(side, {"src/A: x/notes.txt": "v2 of A", "src/B: y/notes.txt": "v2 of B!"})
        os.unlink(side + "/src/old: file.txt")
        shutil.rmtree(side + "/src/Gone: 1")
    code, out, err = as_rsync(root, ["-a", "--delete", "--backup", "--backup-dir=../bk"], {
        "src/A: x/notes.txt": "v1A", "src/B: y/notes.txt": "v1B", "src/old: file.txt": "gone", "src/Gone: 1/deep/x: y": "gone", "src/plain": "x"},
        runs=2, change=change)
    same({k: v for k, v in held(root + "/new/bk").items() if not k.endswith("/")},
         {"A： x/notes.txt": "v1A", "B： y/notes.txt": "v1B", "old： file.txt": "gone", "Gone： 1/deep/x： y": "gone"}, "the safety copy")


@case
def safety_copies_next_to_the_file(root):
    def change(side, there):
        lay(side, {"src/a: 1": "second", "src/D: x/b": "second"})
        os.unlink(side + "/src/gone: 1")
    files = {"src/a: 1": "one", "src/D: x/b": "one", "src/gone: 1": "one", "src/plain": "x"}
    as_rsync(root + "/1", ["-a", "--delete", "--backup"], files, runs=3, change=lambda side, there: None if not os.path.exists(side + "/src/gone: 1") else change(side, there))
    as_rsync(root + "/2", ["-a", "--backup", "--suffix=.old"], files, runs=2, change=lambda side, there: lay(side, {"src/a: 1": "second"}))


@case
def a_safety_copy_on_another_drive(root):
    shm = "/dev/shm"
    if not os.path.isdir(shm) or os.stat(shm).st_dev == os.stat(root).st_dev:
        return
    away = tempfile.mkdtemp(prefix="safenames-test.", dir=shm)
    try:
        lay(root, {"src/a": "x", "dst/old：1": "old", "dst/D：x/li：nk": "->somewhere", "dst/D：x/y": "old"})
        os.utime(root + "/dst/old：1", (1000000000, 1000000000))
        code, out, err = run(root, "to", "-a", "--delete", "-i", "--backup", "--backup-dir=" + away, "--", "src/", "dst/")
        same(held(away), {"old：1": "old", "D：x/": "", "D：x/li：nk": "->somewhere", "D：x/y": "old"}, "the safety copy")
        same(int(os.stat(away + "/old：1").st_mtime), 1000000000, "its time")
        same(names(root + "/dst"), {"a"}, "the destination")
        same(code, 0, "exit code (%s)" % err)
    finally:
        shutil.rmtree(away, ignore_errors=True)


@case
def fresh_safety_copies_survive_the_run(root):
    """With --delete-excluded nothing protects "name~", and the main run would
    have deleted the copies the helper had just made."""
    lay(root, {"src/a": "x", "src/D: x/b": "x", "dst/old：1": "precious", "dst/D： x/old": "precious"})
    code, out, err = run(root, "to", "-a", "--delete", "--delete-excluded", "--backup", "-i", "--", "src/", "dst/")
    same(held(root + "/dst"), {"a": "x", "old：1~": "precious", "D： x/": "", "D： x/b": "x", "D： x/old~": "precious"}, "the destination")


# ---- moving

@case
def moving_leaves_nothing_behind_and_loses_nothing(root):
    lay(root, {"src/a: 1/b": "1", "src/a: 1/c: 2": "2", "src/d: 3": "3", "src/li: nk": "->d: 3", "src/plain": "4", "dst/": ""})
    code, out, err = run(root, "to", "-a", "--remove-source-files", "-i", "--", "src/", "dst/")
    same(held(root + "/dst"), {"a： 1/": "", "a： 1/b": "1", "a： 1/c： 2": "2", "d： 3": "3", "li： nk": "->d: 3", "plain": "4"}, "the destination")
    same(held(root + "/src"), {"a: 1/": ""}, "the source")
    same(code, 0, "exit code (%s)" % err)


# ---- the way back

@case
def restoring_from_a_drive(root):
    code, out, err = as_rsync(root, ["-a", "--delete", "--exclude=*.log"], {
        "src/Docs/normal.txt": "x", "src/Docs/a：b": "x", "dst/Docs/gone：x.txt": "old", "dst/Docs/keep：y.log": "mine", "dst/Old/a：b.txt": "old"},
        direction="from")
    same(deletions(out), ["Docs/gone：x.txt", "Old/", "Old/a:b.txt"], "deleted")


@case
def rules_of_the_way_there_count_on_the_way_back(root):
    """The folder was excluded from the backup, so only this copy of it exists."""
    lay(root, {"src/Work： 2024/a.txt": "x", "dst/Work: 2024/private/key": "only copy", "dst/Work: 2024/old": "old"})
    code, out, err = run(root, "from", "-a", "--delete", "-i", "--exclude=/Work: 2024/private/", "--", "src/", "dst/")
    same(held(root + "/dst"), {"Work: 2024/": "", "Work: 2024/a.txt": "x", "Work: 2024/private/": "", "Work: 2024/private/key": "only copy"}, "the destination")


# ---- the destination is never left through a symlink

@case
def a_symlink_where_a_renamed_folder_goes(root):
    """~/Work: 2024 leads somewhere else: the files there were replaced and
    deleted. rsync puts a folder in the place of the link."""
    kept = outside(root)
    lay(root, {"src/Work： 2024/a.txt": "x", "dst/Work: 2024": "->../outside"})
    code, out, err = run(root, "from", "-a", "--delete", "-i", "--", "src/", "dst/")
    same(held(root + "/outside"), kept, "outside the destination")
    same(held(root + "/dst"), {"Work: 2024/": "", "Work: 2024/a.txt": "x"}, "the destination")
    same(code, 0, "exit code (%s)" % err)


@case
def a_symlink_where_a_renamed_file_goes(root):
    kept = outside(root)
    lay(root, {"src/a:b": "x", "src/c:d": "x", "dst/a：b": "->../outside", "dst/c：d": "->../outside/secret：notes.txt"})
    code, out, err = run(root, "to", "-a", "-i", "--", "src/", "dst/")
    same(held(root + "/outside"), kept, "outside the destination")
    same(held(root + "/dst"), {"a：b": "x", "c：d": "x"}, "the destination")


@case
def a_symlinked_folder_with_keep_dirlinks(root):
    """--keep-dirlinks lets rsync write through the link (newer ones refuse if
    it leads out of the destination). Nothing is ever deleted there."""
    kept = outside(root)
    lay(root, {"src/Docs/normal.txt": "x", "dst/Docs": "->../outside"})
    code, out, err = run(root, "to", "-a", "-K", "--delete", "-i", "--", "src/", "dst/")
    after = held(root + "/outside")
    after.pop("normal.txt", None)
    same(after, kept, "outside the destination")
    assert "is not a real folder" in err, "no note about the symlink: %r" % err
    same(code, 23, "exit code")


@case
def a_symlink_planted_during_the_run(root):
    kept = outside(root)
    lay(root, {"src/Docs/normal.txt": "x", "src/Docs/a:b": "x", "src/Docs/c:d/e": "x", "dst/Docs/old：1": "x"})
    planted = wrapper(root, "rm -rf dst/Docs; ln -s ../outside dst/Docs")
    code, out, err = run(root, "to", "-a", "--delete", "--delete-after", "-i", "--", "src/", "dst/", rsync=planted)
    same(held(root + "/outside"), kept, "outside the destination")
    assert "cannot copy “Docs/a:b”" in err and "is not a real folder" in err, "no note about the symlink: %r" % err
    same(code, 23, "exit code")


@case
def the_destination_is_swapped_during_the_run(root):
    kept = outside(root)
    lay(root, {"src/Docs/a:b": "x", "dst/old：1": "x"})
    swapped = wrapper(root, "mv dst moved; ln -s outside dst")
    code, out, err = run(root, "to", "-a", "--delete", "--delete-after", "-i", "--", "src/", "dst/", rsync=swapped)
    same(held(root + "/outside"), kept, "outside the destination")
    same(deletions(out), [], "deleted although the destination had changed")
    assert "not the folder this run started in" in err, "no note about the swap: %r" % err
    same(code, 23, "exit code")


@case
def a_symlinked_destination_still_works(root):
    """The folder the user picked may well be reached through a symlink."""
    lay(root, {"src/a:b": "x", "real/old：1": "x", "dst": "->real"})
    code, out, err = run(root, "to", "-a", "--delete", "-i", "--", "src/", "dst/")
    same(held(root + "/real"), {"a：b": "x"}, "the destination")
    same(code, 0, "exit code (%s)" % err)


@case
def an_unreadable_folder_is_reported(root):
    if os.geteuid() == 0:
        return                                 # root reads it anyway
    lay(root, {"src/Docs/normal.txt": "x", "dst/Docs/gone：x.txt": "old"})
    os.chmod(root + "/dst/Docs", 0o300)
    try:
        code, out, err = run(root, "to", "-rt", "--delete", "-i", "--", "src/", "dst/")
    finally:
        os.chmod(root + "/dst/Docs", 0o755)
    assert "are kept" in err, "nothing was reported: %r" % err
    same(deletions(out), [], "deleted although the folder could not be read")
    same(code, 23, "exit code")


def fails(numbers, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except OSError as err:
        assert err.errno in numbers, "%s: errno %s" % (args[1:], err.errno)
    else:
        raise AssertionError("%s was opened" % (args[1:],))


@case
def walk_down_refuses_symlinks(root):
    lay(root, {"base/real/deep/": "", "base/link": "->../away", "base/file": "x", "away/keep.txt": "x"})
    base = os.open(root + "/base", os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.close(sn.walk_down(base, "real/deep"))
        for rel in ("link", "link/x", "file", "file/x"):
            fails((errno.ELOOP, errno.ENOTDIR), sn.walk_down, base, rel)
            fails((errno.ELOOP, errno.ENOTDIR), sn.walk_down, base, rel, make=True)
        for rel in ("..", "real/../..", "./real", "real//deep"):
            fails((errno.EINVAL,), sn.walk_down, base, rel)
        fails((errno.ENOENT,), sn.walk_down, base, "nothing/here")
        # a folder on another mount is refused, /proc for one
        os.close(sn.walk_down(base, "real/deep", sn.mount_of(base)))
        top = os.open("/", os.O_PATH | os.O_DIRECTORY)
        fails((errno.EBUSY,), sn.walk_down, top, "proc/sys", sn.mount_of(top))
        os.close(sn.walk_down(top, "proc/sys"))
        os.close(top)
        # so is any folder while that can't be told
        blind = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(blind)
        blind.mount_of = lambda fd: None
        fails((errno.EBUSY,), blind.walk_down, base, "real/deep", sn.mount_of(base))
        os.close(blind.walk_down(base, "real/deep"))
        assert "/" in sn.mount_table(), "no mount points were read"
        os.close(sn.walk_down(base, "new/one", make=True))
        assert os.path.isdir(root + "/base/new/one")
        same(held(root + "/away"), {"keep.txt": "x"}, "the target of the symlink")
    finally:
        os.close(base)


@case
def add_file_stays_in_its_folder(root):
    lay(root, {"base/list": "rules", "base/in/": "", "base/link": "->../away/keep.txt", "base/loose": "->../away/new.txt", "away/keep.txt": "x"})
    base = os.open(root + "/base", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for data in (None, b"new"):
            for name in ("", ".", "..", "../away/new.txt", "in/new.txt", root + "/away/new.txt"):
                fails((errno.EINVAL,), sn.add_file, name, base, data)
            for name in ("link", "loose"):
                fails((errno.ELOOP, errno.EEXIST), sn.add_file, name, base, data)
        sn.add_file("list", base)
        fails((errno.EEXIST,), sn.add_file, "list", base, b"other rules")
        sn.add_file("empty", base)
        sn.add_file("full", base, b"new")
        same(stat.S_IMODE(os.stat(root + "/base/full").st_mode), 0o600, "who may read it")
    finally:
        os.close(base)
    same(held(root), {"base/": "", "base/list": "rules", "base/in/": "", "base/link": "->../away/keep.txt", "base/loose": "->../away/new.txt",
                      "base/empty": "", "base/full": "new", "away/": "", "away/keep.txt": "x"}, "what is there")


@case
def nothing_starts_without_the_list_of_mounts(root):
    files = {"a.txt": "old", "gone？.txt": "x", "gone.txt": "x", "drive/keep.txt": "x"}
    lay(root + "/src", {"a.txt": "new", "b?.txt": "x"})
    lay(root + "/dst", files)
    unreadable = """
import builtins, io
def changed(path, *args, **kw):
    if path != "/proc/self/mountinfo":
        return builtins.open(path, *args, **kw)
    %s
sn.open = changed
"""
    for change, problem in (
            (unreadable % "raise PermissionError(13, 'Permission denied')", "cannot list what is mounted (Permission denied)"),
            (unreadable % "return io.BytesIO(b'')", "cannot list what is mounted (the list is not complete)"),
            (unreadable % "return io.BytesIO(b'36 21 0:32 / /mnt rw - tmpfs none rw\\n')", "cannot list what is mounted (the list is not complete)"),
            (unreadable % "return io.BytesIO(b'21 1 8:1 / / rw - ext4 /dev/sda1 rw\\n36 21 0:3')", "cannot list what is mounted (unknown format)"),
            ("sn.mount_of = lambda fd: None", "cannot tell whether a drive is mounted inside the destination")):
        for more in ((), ("-n",)):
            code, out, err = run(root, "to", "-rt", "--delete", "-i", *more, "--", "src/", "dst/", change=change)
            same((code, out), (1, ""), "exit code and output")
            assert problem in err, err
            same(held(root + "/dst"), dict(files, **{"drive/": ""}), "the destination")
    code, out, err = run(root, "to", "-rt", "--delete", "-i", "--", "src/", "dst/")
    same((code, err, names(root + "/dst")), (0, "", {"a.txt", "b？.txt"}), "the same job with the list")


OWN = ["unshare", "-Urm"]          # a namespace in which a test may mount things


def can_mount(root):
    try:
        return subprocess.run(OWN + ["mount", "--bind", root, root], stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


@case
def a_drive_that_appears_during_the_run(root):
    """It covers folders this file has already looked into and holds files of
    the same names. Where mounting is not allowed, these folders only claim to
    be on another drive."""
    drive = {"photo.txt": "precious", "gone？.txt": "precious", "more.txt": "precious"}
    lay(root + "/drive", drive)
    allowed = can_mount(root)
    claim = """
real = sn.mount_of
def mount_of(fd):
    there = sn.os.readlink("/proc/self/fd/%d" % fd)
    return -1 if there.endswith(("/nas", "/Docs")) and sn.os.path.exists("there") else real(fd)
sn.mount_of = mount_of
"""
    for flags in (["--delete-after"], ["--delete-delay", "--force"], ["--delete-after", "--backup"]):
        shutil.rmtree(root + "/dst", ignore_errors=True)
        lay(root, {"src/a.txt": "x", "src/b?.txt": "x", "src/Docs/c.txt": "x",
                   "dst/gone？/nas/photo.txt": "old", "dst/gone？/x.txt": "old", "dst/Docs/gone？.txt": "old", "dst/Docs/c.txt": "x"})
        if os.path.exists(root + "/there"):
            os.unlink(root + "/there")
        mount = "mount --bind drive dst/gone？/nas; mount --bind drive dst/Docs" if allowed else ":"
        code, out, err = run(root, "to", "-rt", *flags, "-i", "--", "src/", "dst/", rsync=wrapper(root, "[ -e there ] || { %s; touch there; }" % mount),
                             within=OWN if allowed else (), change=None if allowed else claim)
        same(held(root + "/drive"), drive, "the drive")
        same(code, 23, "exit code (%s)" % err)
        for there in ("gone？/nas", "Docs"):
            assert "a drive is mounted inside “%s”" % there in err, err
        left = held(root + "/dst")
        same([left.get("gone？/nas/photo.txt"), left.get("Docs/gone？.txt")], ["old", "old"], "what the drive covers")
        assert {"a.txt", "b？.txt"} <= set(left) and "gone？/x.txt" not in left, left


@case
def a_drive_that_was_there_before(root):
    """In a folder the job has too, what else is there is rsync's to judge, except
    for names it can't: those are this file's, and it stays out. In a folder the
    job doesn't have, rsync would empty the drive as well: it is kept from that."""
    if not can_mount(root):
        return print("     not checked: mounting in a namespace of its own is not allowed here")
    lay(root, {"src/Docs/new.txt": "x", "src/a?/new.txt": "x", "src/gone？.txt": "-", "dst/Docs/": "", "dst/a？/": "", "dst/old？.txt": "x",
               "drive/old？.txt": "precious", "drive/old？/deep.txt": "precious", "usb/plain.txt": "precious"})
    within = OWN + ["sh", "-c", 'mount --bind drive dst/Docs; mount --bind drive dst/a？; mount --bind usb dst/Old/nas; exec "$@"', "sh"]
    for flags in (["--delete"], ["--delete-after"], ["--delete", "-n"]):
        lay(root, {"dst/Old/nas/": "", "dst/Old/x.txt": "x"})
        code, out, err = run(root, "to", "-rt", *flags, "-i", "--", "src/", "dst/", within=within)
        same(code, 23, "exit code (%s)" % err)
        for there in ("Docs", "a？"):
            assert "a drive is mounted" in err and "“%s" % there in err, err
        kept = held(root + "/drive")
        same([kept.get("old？.txt"), kept.get("old？/deep.txt")], ["precious", "precious"], "the drive (%s)" % " ".join(flags))
        same(held(root + "/usb"), {"plain.txt": "precious"}, "the drive in a folder that goes (%s)" % " ".join(flags))


@case
def the_destination_is_bound_to_its_inode(root):
    lay(root, {"dst/": "", "away/": "", "other/": ""})
    path = root + "/dst"
    dest = sn.Destination(path + "/")
    fd = dest.open()
    same(os.fstat(fd).st_ino, os.stat(path).st_ino, "the folder that was opened")
    os.close(fd)
    os.rename(path, root + "/moved")
    os.symlink("away", path)                    # the same path, now a symlink
    fails((errno.ELOOP, errno.ENOTDIR), dest.open)
    os.unlink(path)
    os.rename(root + "/other", path)            # the same path, another real folder
    fails((errno.ESTALE,), dest.open)
    # a destination rsync still has to create: opened once it is there
    dest = sn.Destination(root + "/new/one")
    fails((errno.ENOENT,), dest.open)
    os.symlink("away", root + "/new")
    os.mkdir(root + "/away/one")
    fails((errno.ELOOP, errno.ENOTDIR), dest.open)
    os.unlink(root + "/new")
    os.makedirs(root + "/new/one")
    os.close(dest.open())


# ---- stopping

@case
def stop_ends_rsync_and_cleans_up(root):
    lay(root, {"src/a:b": "x", "dst/": "", "tmp/": ""})
    slow = wrapper(root, "touch started; exec sleep 60")
    proc = subprocess.Popen([sys.executable, "-I", "-B", HELPER, "to", slow, "-a", "--", "src/", "dst/"], cwd=root,
                            env=dict(os.environ, TMPDIR=root + "/tmp"), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    try:
        for _ in range(200):
            if os.path.exists(root + "/started"):
                break
            time.sleep(0.05)
        begin = time.monotonic()
        os.killpg(proc.pid, signal.SIGTERM)     # as the plugin does
        err = proc.communicate(timeout=20)[1].decode()
        assert time.monotonic() - begin < 3, "it took %.1f seconds" % (time.monotonic() - begin)
        same((proc.returncode, err), (20, ""), "exit code and message")
        same(os.listdir(root + "/tmp"), [], "temporary files")
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)


def attempt(fn):
    root = os.path.realpath(tempfile.mkdtemp(prefix="safenames-test."))
    try:
        fn(root)
        return None
    except AssertionError as err:
        return str(err)
    except Exception as err:                    # a broken test must not pass for a good one
        return "%s: %s" % (type(err).__name__, err)
    finally:
        for path, dirs, _ in os.walk(root):
            for name in dirs:
                full = os.path.join(path, name)
                if not os.path.islink(full) and not os.access(full, os.R_OK | os.X_OK):
                    os.chmod(full, stat.S_IRWXU)
        shutil.rmtree(root, ignore_errors=True)


def main():
    wanted = [fn for fn in cases if not sys.argv[1:] or any(word in fn.__name__ for word in sys.argv[1:])]
    failed = 0
    # rsync spends most of its time waiting, so the cases can run side by side
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for fn, problem in zip(wanted, pool.map(attempt, wanted)):
            title = fn.__name__.replace("_", " ")
            print("ok   " + title if problem is None else "FAIL %s\n     %s" % (title, problem))
            failed += problem is not None
    print("%d of %d failed" % (failed, len(wanted)) if failed else "all %d passed" % len(wanted))
    return 1 if failed else 0


sys.exit(main())
