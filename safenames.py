#!/usr/bin/env python3
"""Run an rsync job with names made safe for FAT/exFAT/NTFS.

usage: safenames.py to|from rsync [OPTIONS...] -- SRC DST

"to":   names in SRC that such file systems can't store are written to DST
        with look-alike characters (a:b -> a：b, "end." -> "end．").
"from": the reverse, for copying such a backup back.

The mapping is fixed, so the next run finds the renamed files under the same
names and rsync's normal size/time check skips unchanged ones.

The result is meant to be the one rsync would leave behind if DST could store
the names of SRC. rsync knows nothing of the renaming, so the questions it would
answer wrongly are put to it in a form it understands:

  1. rsync lists SRC with the job's filters. What it lists is copied and nothing
     else: the passes of step 4 are given these names, not the filters.
  2. With deleting on, DST is searched for entries rsync would overlook or
     misjudge because they have another name there. Whether one may go is decided
     by rsync as well: they are laid out in a temporary folder, as empty files
     under their real names, and a dry run of --delete says which of them it
     would remove. So whatever the filters exclude or protect stays on DST.
  3. The job's own rsync runs with every unsafe name left out and every renamed
     name protected from --delete.
  4. Each unsafe entry gets an rsync pass of its own to its renamed path, a
     folder together with everything in it that keeps its name.

What step 2 found is deleted before step 3 (rsync, too, deletes before it copies
unless told otherwise), with --delete-after and --delete-delay after step 4.
Those deletions are the only ones this file makes itself. It reaches them through
folder descriptors, DST included, that are opened from "/" down without following
a single symlink, and never enters a drive mounted inside DST. If anything about
an entry is unclear, it stays and the run says so.

Output keeps rsync's format, with paths as in SRC, so the plugin can parse it.
Exit code: the most serious rsync exit code of all passes.
"""
import errno
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

# ---- names

UNSAFE = ':?<>"*|\\'
LOOKALIKE = "：？＜＞＂＊｜＼"
TO_SAFE = {ord(a): b for a, b in zip(UNSAFE, LOOKALIKE)}
TO_SAFE.update({c: chr(0x2400 + c) for c in range(1, 32)})          # control chars -> ␁..␟
TO_UNIX = {ord(b): a for a, b in zip(UNSAFE, LOOKALIKE)}
TO_UNIX.update({0x2400 + c: chr(c) for c in range(1, 32)})
TRAIL_SAFE = {".": "．", " ": "␠"}   # trailing dots are dropped by FAT/exFAT
TRAIL_UNIX = {v: k for k, v in TRAIL_SAFE.items()}
RENAMED_CHARS = frozenset(map(chr, TO_UNIX)) | frozenset(TRAIL_UNIX)


def _trail(name, table):
    stripped = name.rstrip("".join(table))
    return stripped + "".join(table[c] for c in name[len(stripped):])


def to_safe(name):
    return _trail(name.translate(TO_SAFE), TRAIL_SAFE)


def to_unix(name):
    return _trail(name, TRAIL_UNIX).translate(TO_UNIX)


def fold(name):
    """`name` the way a drive that ignores case compares it: letter by letter,
    so "ß" stays what it is and doesn't become "SS"."""
    if name.isascii():
        return name.upper()
    return "".join(big if len(big) == 1 else c for c, big in ((c, c.upper()) for c in name))


def name_patterns(direction):
    """(unsafe, renamed): rsync patterns for the names that need renaming in
    this direction, and for those that look as if they had been renamed."""
    ascii_patterns = ["*[%s]*" % c for c in UNSAFE if c != "\\"] + ["*\\\\*", "*[\x01-\x1f]*", "*.", "* "]
    look_patterns = ["*%s*" % chr(c) for c in TO_UNIX] + ["*%s" % c for c in TRAIL_UNIX]
    return (ascii_patterns, look_patterns) if direction == "to" else (look_patterns, ascii_patterns)


def escape(text):
    return re.sub(r"([\\*?\[])", r"\\\1", text)


def literal(path):
    """`path` as an rsync pattern that matches this one path below the top of
    the transfer. A pattern without wildcards is compared as it is, in one with
    wildcards a backslash takes the meaning from the next character."""
    return "/" + (escape(path) if re.search(r"[*?\[]", path) else path)


# ---- output

LIST_RE = re.compile(rb"^(\S)\S{9}\s+[\d,.]+\s+\S+ \d\d:\d\d:\d\d (.*)$")
ITEM_RE = re.compile(rb"^([<>ch.*][fdLDS]\S{9} )(.*)$")
DELETING_RE = re.compile(rb"^(\*deleting\s+)(.*)$")
PINNED_RE = re.compile(rb"^(cannot delete non-empty directory: )(.*)$")
CREATED_RE = re.compile(rb"^created ([\d.,]+ )?director(y|ies) ")
IO_ERROR_LINE = b"IO error encountered -- skipping file deletion"
NEW = {"-": b">f+++++++++ ", "l": b"cL+++++++++ ", "p": b"cS+++++++++ ", "s": b"cS+++++++++ ", "b": b"cD+++++++++ ", "c": b"cD+++++++++ "}


def out(line):
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()


def shown(path):
    """A path the way rsync prints it: control characters as \\#ooo, so that a
    line break in a file name can't pass for a line of output."""
    return re.sub(rb"[\x01-\x08\x0a-\x1f]|\\(?=#[0-9]{3})", lambda m: b"\\#%03o" % m.group()[0], os.fsencode(path))


def unescape(raw):
    return re.sub(rb"\\#([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), raw)


def note(text):
    text = re.sub(r"[\x00-\x1f\x7f]", lambda m: "\\#%03o" % ord(m.group()), text)
    sys.stderr.write("safe names: %s\n" % text)
    sys.stderr.flush()


def reason(err):
    return getattr(err, "strerror", None) or str(err)


# ---- the job's options

# Options with a value, which may also be the next argument ("--exclude X")
VALUED = frozenset("""
    address backup-dir block-size bwlimit cc checksum-choice checksum-seed chmod chown compare-dest compress-choice
    compress-level compress-threads config confine-root contimeout copy-as copy-dest debug dparam early-input exclude
    exclude-from files-from filter groupmap iconv include include-from info link-dest log-file log-file-format log-format
    max-alloc max-delete max-size min-size modify-window nice only-write-batch out-format outbuf partial-dir password-file
    port protocol read-batch remote-option rsh rsync-path skip-compress sockopts stderr stop-after stop-at suffix temp-dir
    time-limit timeout usermap write-batch zc zl zt""".split())
LETTERS = {"0": "from0", "@": "modify-window", "B": "block-size", "C": "cvs-exclude", "K": "keep-dirlinks", "L": "copy-links",
           "M": "remote-option", "O": "omit-dir-times", "R": "relative", "T": "temp-dir", "a": "archive", "b": "backup",
           "d": "dirs", "e": "rsh", "f": "filter", "k": "copy-dirlinks", "l": "links", "m": "prune-empty-dirs", "n": "dry-run",
           "q": "quiet", "r": "recursive", "t": "times", "u": "update", "x": "one-file-system"}
FILTERS = frozenset(["filter", "exclude", "include", "exclude-from", "include-from", "F"])
MOVES = frozenset(["remove-source-files", "remove-sent-files"])
DELETES = frozenset(["del", "delete", "delete-before", "delete-during", "delete-delay", "delete-after", "delete-excluded"])
# These change where a file goes, what is compared with it or what is written at
# all, in ways the passes of step 4 can't follow.
UNSUPPORTED = frozenset("""relative files-from compare-dest copy-dest link-dest read-batch write-batch only-write-batch
    list-only iconv daemon server sender""".split())
# Settled by the listing of step 1 or done by this file; a pass must not decide
# about them again from its own point of view.
NOT_IN_A_PASS = FILTERS | DELETES | frozenset("""recursive inc-recursive i-r dirs old-dirs old-d implied-dirs i-d
    prune-empty-dirs one-file-system cvs-exclude from0 safe-links copy-unsafe-links max-delete force ignore-errors
    delete-missing-args ignore-missing-args mkpath stats""".split())

CLEAR_RE = re.compile(r"(clear|!),?$")
PER_DIR_RE = re.compile(r"dir-merge|:")
MERGE_RE = re.compile(r"(?:merge(?:,([^ _]*))?|\.,?([^ _]*))(?:[ _](.*))?$", re.S)


class Refused(Exception):
    """The job asks for something safe names can't do right. Raised before
    anything is written."""


def about(name):
    """The option a name is about: "no-r", "no-recursive" and "recursive" are
    all about "recursive"."""
    bare = name[3:] if name.startswith("no-") else name
    return LETTERS.get(bare, bare)


def spell(options):
    return [("-" if len(name) == 1 else "--") + name + ("" if value is None else "=" + value) for name, value in options]


def rule_lines(path, nul):
    """The lines of a filter file. If it can't be read, rsync says so itself in
    step 1 and nothing runs."""
    if path == "-":
        raise Refused("filter rules can't come from the standard input: only the first pass would get them")
    try:
        with open(path, "rb") as rules:
            data = rules.read()
    except (OSError, ValueError):
        return []
    return data.split(b"\0") if nul else re.split(rb"\r\n|\r|\n", data)


class Options:
    """The options of the job, every way to write one brought to the same form:
    "-avn" becomes three, "-f X", "-fX" and "--filter X" become "--filter=X"."""

    def __init__(self, args):
        self.all = []                              # (long name, or the letter of one without; value or None)
        rest = iter(args)
        for arg in rest:
            if arg.startswith("--") and len(arg) > 2:
                name, attached, value = arg[2:].partition("=")
                if not attached:
                    value = self._next(rest, arg) if name in VALUED else None
                self.all.append((name, value))
            elif arg.startswith("-") and arg not in ("-", "--"):
                letters = arg[1:]
                while letters:
                    name, letters, value = LETTERS.get(letters[0], letters[0]), letters[1:], None
                    if name in VALUED:             # the rest of the cluster is the value ("-essh")
                        value = letters[1 if letters[0] == "=" else 0:] if letters else self._next(rest, arg)
                        letters = ""
                    self.all.append((name, value))
            else:
                raise Refused("“%s” is not an rsync option" % arg)
        for name, _ in self.all:
            if name in UNSUPPORTED:
                raise Refused("--%s can't be combined with safe names" % name)

    @staticmethod
    def _next(rest, arg):
        value = next(rest, None)
        if value is None:
            raise Refused("%s needs a value" % arg)
        return value

    def on(self, *names):
        """Whether one of these is in effect. As in rsync, the last word counts."""
        state = False
        for name, _ in self.all:
            if about(name) in names:
                state = not name.startswith("no-")
        return state

    def value(self, name):
        return next((value for given, value in reversed(self.all) if given == name), None)

    def number(self, name):
        try:
            return int(self.value(name))
        except (TypeError, ValueError):
            return None

    def only(self, *names):
        return [(name, value) for name, value in self.all if about(name) in names]

    def without(self, names):
        return [(name, value) for name, value in self.all if about(name) not in names]

    def filters(self, scratch):
        """(rules, per_dir): the filter rules that count, and whether some are
        read from files in the folders themselves.

        A "clear" rule drops all rules before it. rsync would drop those this
        file puts in front as well, so it is carried out here and not passed on."""
        nul = False                                # --from0 counts for the files named after it
        rules, per_dir = [], False
        for name, value in self.all:
            if about(name) == "from0":
                nul = not name.startswith("no-")
                rules.append(("from0" if nul else "no-from0", None))
                continue
            if name not in FILTERS:
                continue
            if name in ("exclude", "include") and value == "!" or name == "filter" and CLEAR_RE.match(value):
                rules, per_dir = [rule for rule in rules if about(rule[0]) == "from0"], False
                continue
            if name == "F" or name == "filter" and PER_DIR_RE.match(value):
                per_dir = True
            elif name in ("exclude-from", "include-from"):
                lines = rule_lines(value, nul)
                if b"!" in lines:
                    rules, per_dir = [rule for rule in rules if about(rule[0]) == "from0"], False
                    after = len(lines) - lines[::-1].index(b"!")
                    value = scratch.file((b"\0" if nul else b"\n").join(lines[after:]))
            elif name == "filter" and MERGE_RE.match(value):
                per_dir |= self._check_merge(MERGE_RE.match(value), nul)
            rules.append((name, value))
        return rules, per_dir

    @staticmethod
    def _check_merge(rule, nul):
        """Looks through a merged rule file. What clears the list or leads to
        more files is refused, it would act on the rules this file adds."""
        modifiers, path = rule.group(1) or rule.group(2) or "", rule.group(3) or ""
        lines = rule_lines(path, nul)
        if "-" in modifiers or "+" in modifiers:
            return False                           # bare patterns, no rules
        if "C" in modifiers or "w" in modifiers:
            lines = b" ".join(lines).split()
        per_dir = False
        for line in lines:
            text = line.decode("utf-8", "replace")
            if CLEAR_RE.match(text) or "C" not in modifiers and re.match(r"merge|\.", text):
                raise Refused("the filter file “%s” has a “clear” or “merge” rule in it: put the rules into the job itself" % path)
            per_dir |= "C" not in modifiers and PER_DIR_RE.match(text) is not None
        return per_dir


# ---- folders by descriptor

def mount_of(fd):
    """The kernel's number for the mount an open folder lies on, or None if it
    can't be told. Every mount has its own, a second one of the same drive too."""
    try:
        with open("/proc/self/fdinfo/%d" % fd) as lines:
            return next((int(line[7:]) for line in lines if line.startswith("mnt_id:")), None)
    except (OSError, ValueError):
        return None


def mount_table():
    """{mount point: file system type} of this system. Without the whole list a
    drive that ignores case would look like any other folder."""
    table = {}
    try:
        with open("/proc/self/mountinfo", "rb") as lines:
            for line in lines:
                fields, _, rest = line.partition(b" - ")
                point = fields.split(b" ")[4]
                for code, char in ((b"\\040", b" "), (b"\\011", b"\t"), (b"\\012", b"\n"), (b"\\134", b"\\")):
                    point = point.replace(code, char)
                table[os.fsdecode(point)] = os.fsdecode(rest.split(b" ")[0])
    except (OSError, IndexError) as err:
        raise Refused("cannot list what is mounted (%s)" % (reason(err) if isinstance(err, OSError) else "unknown format"))
    if "/" not in table:
        raise Refused("cannot list what is mounted (the list is not complete)")
    return table


def open_folder(name, dir_fd, mount=None, flags=os.O_RDONLY):
    """The folder `name` in dir_fd. A symlink fails with ELOOP or ENOTDIR. One
    that is not on `mount`, if that is given, fails with EBUSY: a drive that
    appeared inside the destination is not this job's to empty."""
    fd = os.open(name, flags | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    if mount is not None and mount_of(fd) != mount:
        os.close(fd)
        raise OSError(errno.EBUSY, "a drive is mounted here")
    return fd


def walk_down(base_fd, rel, mount=None, make=False):
    """The folder `rel` below base_fd, following nothing on the way. With
    `make`, folders that are missing are created."""
    fd = os.dup(base_fd)
    try:
        for part in rel.split("/") if rel else []:
            if part in ("", ".", ".."):
                raise OSError(errno.EINVAL, "the path leads out of the folder")
            if make:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            deeper = open_folder(part, fd, mount, os.O_PATH)
            os.close(fd)
            fd = deeper
        return open_folder(".", fd)
    finally:
        os.close(fd)


def add_file(name, dir_fd, data=None):
    """Makes the file `name` in dir_fd, with `data` in it. Without, a file that is
    there will do and stays as it is."""
    if name in ("", ".", "..") or "/" in name:
        raise OSError(errno.EINVAL, "the name leads out of the folder")
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (0 if data is None else os.O_EXCL)
    with open(os.open(name, flags, 0o600, dir_fd=dir_fd), "ab") as made:
        made.write(data or b"")


def is_folder(path):
    """True for a folder, False for anything else, a symlink to a folder too.
    None if there is nothing."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return None


class Destination:
    """The folder the run was confirmed for. Its path is resolved once, before
    anything is written, and what exists of it stays open until the end. That
    keeps it recognisable: FAT has no inode numbers of its own, the kernel makes
    up new ones for a folder it had forgotten in between."""

    def __init__(self, path):
        real = os.path.realpath(path).strip("/")
        self.parts, self.missing = real.split("/") if real else [], []
        while True:
            try:
                self.pinned = os.open("/" + "/".join(self.parts), os.O_PATH | os.O_DIRECTORY)
                break
            except OSError:
                if not self.parts:
                    raise
                self.missing.insert(0, self.parts.pop())

    def open(self):
        """The folder, reached from "/" without following a link. ESTALE if the
        path leads somewhere else than at the start."""
        top = os.open("/", os.O_PATH | os.O_DIRECTORY)
        try:
            fd = walk_down(top, "/".join(self.parts))
        finally:
            os.close(top)
        try:
            if not os.path.samestat(os.fstat(fd), os.fstat(self.pinned)):
                raise OSError(errno.ESTALE, "it is not the folder this run started in any more")
            return walk_down(fd, "/".join(self.missing))
        finally:
            os.close(fd)


def ignores_case(path):
    """Whether names that differ only in case mean the same file at `path`: then
    an entry is also found with its case swapped, though no such name is listed.
    (Not by inode numbers. FUSE gives the same file another one for every way to
    write it.) An empty folder is judged by the one it lies in. A drive with
    nothing on it goes by its type, and if that leaves it open, by the answer
    that loses no file."""
    path = os.path.realpath(path)
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    swap = {ord(c): c.swapcase() for c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    table = mount_table()
    while True:
        try:
            names = set(os.listdir(path))
        except OSError:
            names = set()
        for name in names:
            other, full = name.translate(swap), os.path.join(path, name)
            if other in names and other != name:
                return False
            if other != name and full not in table and os.path.lexists(full):
                return os.path.lexists(os.path.join(path, other))
        if path in table or path == "/":
            return table.get(path) in ("vfat", "msdos", "exfat", "fuseblk")
        path = os.path.dirname(path)


def leads_out(target, rel):
    """rsync's rule for --safe-links: whether the symlink `rel` points out of
    the copied tree. A pass that starts further down would count from there."""
    if not target or target.startswith("/") or target.endswith("/..") and len(target) > 3:
        return True
    if "/../" in re.sub(r"^(\.\./+)+", "", target):
        return True
    depth = rel.count("/")
    for part in target.split("/"):
        depth += {"": 0, ".": 0, "..": -1}.get(part, 1)
        if depth < 0:
            return True
    return False


class Scratch:
    """A private temporary folder, made when it is first needed."""

    def __init__(self):
        self.path = None

    def folder(self):
        if self.path is None:
            self.path = tempfile.mkdtemp(prefix="omarsync-")
        return tempfile.mkdtemp(dir=self.path)

    def file(self, data):
        path = os.path.join(self.folder(), "list")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def remove(self):
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)


class Entry:
    """Something on DST that SRC does not have."""
    __slots__ = ("there", "real", "is_dir", "in_the_way", "inside", "stuck", "goes", "full")

    def __init__(self, there, real, is_dir, in_the_way=False):
        self.there = there                         # its path below DST
        self.real = real                           # the same with the names SRC would use, None if it can't have one
        self.is_dir = is_dir
        self.in_the_way = in_the_way               # a folder where SRC has something else of that name
        self.inside = {}                           # name on DST -> Entry
        self.stuck = False                         # can't be looked into, so it stays
        self.goes = False                          # the verdict. In the way: everything in it may go
        self.full = False                          # may go, but something in it has to stay


class LimitReached(Exception):
    """--max-delete is used up."""


class Unsure(Exception):
    """rsync gave no verdict."""


# ---- the job

FINE = (0, 23, 24, 25)           # exit codes after which the run goes on
OTHER_KIND = "something else has its place on the destination"


class Job:
    def __init__(self, direction, rsync, options, src, dst, scratch):
        self.direction, self.rsync, self.options, self.dst, self.scratch = direction, rsync, options, dst, scratch
        self.rename, self.unrename = (to_safe, to_unix) if direction == "to" else (to_unix, to_safe)
        if re.search(r"(^|/)\.\.?$", src):
            src += "/"                             # rsync takes "x/." and "x/.." for the contents as well
        self.src, self.contents = src, src.endswith("/")
        self.src_base = src if self.contents else (os.path.dirname(src) or ".")
        on = options.on
        self.dry, self.quiet = on("dry-run"), on("quiet")
        self.recursive = on("recursive", "archive")
        self.deleting, self.force = on(*DELETES), on("force")
        self.max_delete = options.number("max-delete")
        if self.max_delete is not None and self.max_delete < 0:
            self.max_delete = None                 # no limit, as in rsync
        self.deleted = 0
        self.backup_dir = options.value("backup-dir")
        if self.backup_dir:                        # relative ones are meant below DST
            self.backup_dir = os.path.join(os.path.abspath(dst), self.backup_dir)
        self.backup = on("backup") or bool(self.backup_dir)
        self.suffix = options.value("suffix")
        if self.suffix is None:
            self.suffix = "" if self.backup_dir else "~"
        self.copies = []         # paths on DST of what this file has put away instead of deleting it
        self.late = on("delete-after", "delete-delay")
        self.rules, self.per_dir = options.filters(scratch)
        self.keep_times = on("times", "archive") and not on("omit-dir-times")

        self.codes = []
        self.kids = {}           # folder in SRC -> {name: kind}, kind being the first letter of "ls -l"
        self.incomplete = False  # something in SRC could not be read
        self.skipped = set()
        self.hidden = []         # skipped names the main run would copy
        self.pruned = set()      # empty folders the job leaves out
        self.passes = []         # (path, kind) of every unsafe entry, parents first
        self.cargo = {}          # unsafe folder -> [(path, kind)] of what its pass copies
        self.kept_folders = []   # folders the main run would take for empty
        self.absent = set()      # unsafe folders that are not on DST after all
        self.extra = []          # Entries this file deletes, if rsync agrees
        self.strangers = []      # folders the main run deletes, if the filters let it
        self.shields = []        # paths on DST the main run must not delete
        self.hold = False        # nothing renamed may be deleted at all
        self.cleared = set()     # folders in the way that are empty now, or would be in a real run
        self.times = {}          # folders the passes write into -> the times rsync had given them
        self.targets = {"": ""}
        self.dest = Destination(dst)
        self.base, self.mount, self.nowhere = None, None, None
        self.blind = ignores_case(dst)

    def complain(self, text, code=23):
        note(text)
        self.codes.append(code)

    def on_src(self, rel):
        return os.path.join(self.src_base, rel)

    def to(self, rel):
        """Where `rel` goes, below DST."""
        if rel not in self.targets:
            parent, name = os.path.split(rel)
            self.targets[rel] = os.path.join(self.to(parent), self.rename(name))
        return self.targets[rel]

    def looks_renamed(self, rel):
        name = os.path.basename(rel)
        return self.unrename(name) != name

    def result(self):
        bad = [c for c in self.codes if c not in FINE]
        if bad:
            return bad[0] if bad[0] > 0 else 128 - bad[0]     # ended by a signal, in the way of a shell
        return next((c for c in (23, 24, 25) if c in self.codes), 0)

    def run(self):
        if not self.read_source():
            return self.result()
        if self.is_file and not self.dst.endswith("/") and not os.path.isdir(self.dst):
            # "rsync FILE NAME": the copy gets the name the job gives it
            self.codes.append(run([self.rsync] + spell(self.options.all) + ["--", self.src, self.dst])[0])
            return self.result()
        if self.deleting or self.force:
            self.survey()
            self.judge()
            if self.extra and not self.rsync_accepts_the_job():
                return self.result()
        self.delete(only_in_the_way=self.late)
        if not self.main_run() or not self.passes and not self.extra or not self.back_to_destination():
            return self.result()
        if self.copy_renamed():
            if self.late:
                self.judge_again()
                self.delete()
            self.restore_times()
        return self.result()

    # ---- step 1: what the job copies

    def list_source(self, *more):
        """(path, kind) of what the job copies, or None if rsync can't tell."""
        same_view = self.options.only("copy-links", "copy-dirlinks", "copy-unsafe-links", "one-file-system", "cvs-exclude", *more)
        listing = subprocess.run([self.rsync, "--list-only", "-8", "-r" if self.recursive else "-d"]
                                 + spell(same_view + self.rules) + ["--", self.src], stdout=subprocess.PIPE)
        if listing.returncode not in (0, 24):      # 24: gone while listing, so there is nothing to copy
            self.codes.append(listing.returncode)
        if listing.returncode not in FINE:
            note("could not list the source (rsync exit %d)" % listing.returncode)
            return None
        self.incomplete = self.incomplete or listing.returncode == 23
        found = (LIST_RE.match(line) for line in listing.stdout.split(b"\n"))
        return [(os.fsdecode(unescape(m.group(2))), m.group(1).decode()) for m in found if m]

    def read_source(self):
        entries = self.list_source("prune-empty-dirs")
        if entries is None:
            return False
        if self.options.on("prune-empty-dirs"):
            self.pruned = {rel for rel, kind in self.list_source() or () if kind == "d"} - {rel for rel, _ in entries}
        self.top_listed = any(rel == "." for rel, _ in entries)
        entries = [entry for entry in entries if entry[0] != "."]
        if not self.recursive and not self.options.on("dirs", "old-dirs", "old-d"):
            # rsync skips folders then, and with them everything in them
            entries = [] if self.contents else [e for e in entries if e[1] != "d"]
            self.top_listed = False
        self.is_file = not self.contents and len(entries) == 1 and entries[0][1] != "d"
        self.assign(entries)
        return True

    def skip(self, rel, text):
        self.skipped.add(rel)
        self.complain(text)

    def assign(self, entries):
        """Decides who copies what: the main run, a pass of its own, or nobody."""
        for rel, kind in entries:
            parent, name = os.path.split(rel)
            self.kids.setdefault(parent, {})[name] = kind
        for parent in self.kids:
            self.skip_same_names(parent)
        copied_by = {}                             # folder -> root of its pass, "" for the main run, None for nobody
        held = set()                               # folders in which the main run copies something
        first = {}                                 # on a drive that ignores case: folded path -> (path, kind)
        for rel, kind in entries:
            parent, name = os.path.split(rel)
            by = copied_by.get(parent, "")
            unsafe = self.rename(name) != name
            if by is not None and rel not in self.skipped and self.blind:
                other = first.setdefault(fold(self.to(rel)), (rel, kind))
                # Two folders become one. That does no harm unless the job
                # deletes: each would then throw out what the other one brought.
                if other[0] != rel and not (kind == other[1] == "d" and not self.deleting):
                    self.skip(rel, "“%s” and “%s” differ only in case, which this drive can't tell apart: “%s” is skipped, "
                              "rename one of them" % (other[0], rel, rel))
            if by is None or rel in self.skipped:
                if by == "" and not unsafe:
                    self.hidden.append(rel)
                by = None
            elif unsafe:
                self.passes.append((rel, kind))
                by = rel
                if kind == "d":
                    self.cargo[rel] = []
            elif by:
                self.cargo[by].append((rel, kind))
            elif kind != "d":
                while parent and parent not in held:
                    held.add(parent)
                    parent = os.path.dirname(parent)
            if kind == "d":
                copied_by[rel] = by
        if self.options.on("prune-empty-dirs"):
            self.kept_folders = [rel for rel, by in copied_by.items() if by == "" and rel not in held]

    def skip_same_names(self, parent):
        """Names that would become the same one: only one is copied, the one that
        has that name already if there is any."""
        same = {}
        for name in self.kids[parent]:
            same.setdefault(self.rename(name), []).append(name)
        for target, names in same.items():
            if target in (".", ".."):
                # Copied back, "．" and "．．" become "." and "..": the pass
                # would write into, and empty, the destination or the folder
                # above it. A drive can hold such names.
                for name in names:
                    self.skip(os.path.join(parent, name), "“%s” would become “%s”, which leads out of its folder: skipped"
                              % (os.path.join(parent, name), os.path.join(self.to(parent), target)))
            elif len(names) > 1:
                names.sort(key=lambda name: name != target)
                for name in names[1:]:
                    self.skip(os.path.join(parent, name), "“%s” and “%s” in “%s” get the same name: “%s” is skipped, "
                              "rename one of them" % (names[0], name, parent or ".", name))

    # ---- step 2: what rsync would overlook or misjudge on DST

    def survey(self):
        if self.deleting and self.incomplete and not self.options.on("ignore-errors"):
            # What could not be read looks as if it were gone. rsync deletes
            # nothing at all then, so neither does this.
            note("the source could not be read completely: renamed leftovers on the destination are kept")
            self.deleting, self.hold = False, True
        if not self.top_listed and self.contents or not self.kids and not self.contents:
            return                                 # there is no source
        try:
            self.base = self.dest.open()
        except OSError as err:
            if err.errno != errno.ENOENT:          # else: rsync has yet to create it
                self.complain("cannot open the destination “%s” (%s): renamed leftovers there are kept" % (self.dst, reason(err)))
                self.hold = True
            return
        self.mount = mount_of(self.base)
        if self.mount is None:
            raise Refused("cannot tell whether a drive is mounted inside the destination")
        if self.options.on("one-file-system"):
            top = self.src_base if self.contents else self.src
            self.src_device = os.lstat(top).st_dev if os.path.lexists(top) else None
        try:
            self.look_into(self.base, "", False)
        except OSError as err:
            self.cannot_enter(self.dst, err)

    def syncs(self, rel):
        """Whether rsync looks after what is in this folder: only with recursion,
        and with --one-file-system not where another drive is mounted."""
        if not self.recursive:
            return False
        if not self.options.on("one-file-system"):
            return True
        try:
            return os.stat(self.on_src(rel)).st_dev == self.src_device
        except OSError:
            return False

    def look_into(self, fd, rel, ours):
        """Compares a folder of SRC with its copy. `ours`: it is a renamed folder
        or lies in one, so the main run doesn't delete anything there."""
        here, kinds = self.to(rel), self.kids.get(rel, {})
        expected = {}
        for name in kinds:
            if os.path.join(rel, name) not in self.skipped:
                expected[self.rename(name)] = name
        for name in kinds:
            expected.setdefault(self.rename(name), name)
        with os.scandir(fd) as entries:
            found = {e.name: (e.is_dir(follow_symlinks=False), e.is_symlink()) for e in entries}
        # Two names that are both there are not the same to this drive after all
        folded = {fold(target): target for target in expected if target not in found} if self.blind else {}
        for name, (is_dir, is_link) in sorted(found.items()):
            there = os.path.join(here, name)
            target = name if name in expected else folded.get(fold(name))
            if target is not None:
                mine = expected[target]
                child, kind, renamed = os.path.join(rel, mine), kinds[mine], ours or mine != target
                if target != name and not renamed:
                    self.shields.append(there)     # the same file, written differently
                if child in self.skipped:
                    continue
                if is_dir and kind == "d":
                    if self.syncs(child):
                        self.step_into(fd, name, there, child, renamed)
                elif is_dir:
                    if not renamed:
                        self.strangers.append(Entry(there, child, True, in_the_way=True))
                    elif self.takes_over(child, kind):
                        self.extra.append(Entry(there, child, True, in_the_way=True))
                elif is_link and kind == "d" and self.options.on("keep-dirlinks") and self.syncs(child):
                    self.complain("“%s” is not a real folder on the destination: renamed leftovers in it are kept" % there)
            elif not self.deleting or not rel and not self.contents:
                pass                               # DST itself holds more than this job's folder
            elif not ours and self.unrename(name) == name:
                if is_dir:                         # rsync deletes it, but may not know what is in it
                    self.strangers.append(Entry(there, os.path.join(rel, name), True))
            elif self.rename(name) == name:        # else it isn't from this job, and rsync leaves it alone
                entry = self.leftover(rel, there, is_dir)
                if not entry.stuck:
                    self.extra.append(entry)

    def leftover(self, parent, there, is_dir):
        """The Entry for something in a folder on DST that SRC calls `parent`.
        "．" and "．．" have no name there: they would be "." and "..", and what is
        in them would belong to another folder. So they stay, unopened."""
        name = self.unrename(os.path.basename(there))
        entry = Entry(there, os.path.join(parent, name), is_dir)
        if name in (".", ".."):
            self.complain("“%s” on the destination would become “%s”, which leads out of its folder: kept" % (there, entry.real))
            entry.real, entry.stuck = None, True
        return entry

    def takes_over(self, rel, kind):
        """Whether rsync is sure to put this in the place of a folder DST has
        there. If that hangs on more than the options, nothing is cleared away."""
        on = self.options.on
        if on("ignore-existing", "existing", "ignore-non-existing", "update", "max-size", "min-size"):
            return False
        return self.is_copied(rel, kind)

    def link_target(self, rel):
        try:
            return os.readlink(self.on_src(rel))
        except OSError:
            return ""                              # gone in the meantime

    def is_copied(self, rel, kind):
        """Whether the job copies things of this kind at all."""
        on = self.options.on
        if kind == "l":
            return on("links", "archive") and not (on("safe-links") and leads_out(self.link_target(rel), rel))
        return on("specials", "archive", "D") if kind in "ps" else on("devices", "archive", "D") if kind in "bc" else True

    def step_into(self, fd, name, there, rel, ours):
        try:
            sub = open_folder(name, fd, self.mount)
        except OSError as err:
            return self.cannot_enter(there, err)
        try:
            self.look_into(sub, rel, ours)
        except OSError as err:
            self.cannot_enter(there, err)
        finally:
            os.close(sub)

    def cannot_enter(self, there, err):
        if err.errno == errno.ENOENT:
            return
        if err.errno in (errno.ELOOP, errno.ENOTDIR):
            self.complain("“%s” is not a real folder on the destination: renamed leftovers in it are kept" % there)
        elif err.errno == errno.EBUSY:
            self.complain("a drive is mounted inside “%s”: renamed leftovers there are kept" % there)
        else:
            self.complain("cannot open “%s” on the destination (%s): renamed leftovers in it are kept" % (there, reason(err)))

    def judge(self):
        """Leaves in `extra` what may be deleted, and turns what has to stay in
        a folder the main run deletes into `shields`."""
        if not self.extra and not self.strangers:
            return
        if self.per_dir:
            # These rules come from files in the folders themselves
            if self.extra:
                self.complain("the job reads filter rules from files in the folders: renamed leftovers on the destination are kept")
            self.extra, self.hold = [], True
            return
        try:
            # First without looking inside: what the filters keep as a whole, a
            # safety copy or somebody else's cache, needs no closer look. About a
            # folder that is in the way rsync doesn't ask them, only about what
            # is in it.
            self.ask([e for e in self.extra + self.strangers if not e.in_the_way])
            self.extra = [e for e in self.extra if e.goes or e.in_the_way]
            self.strangers = [e for e in self.strangers if e.goes or e.in_the_way]
            for entry in self.extra + self.strangers:
                if entry.is_dir:
                    self.read_entry(entry)
            self.strangers = [e for e in self.strangers if self.has_other_names(e)]
            self.ask([e for e in self.extra if e.is_dir] + self.strangers)
        except (OSError, Unsure, RecursionError) as err:
            return self.cannot_judge(err)
        for entry in self.strangers:
            self.shields.extend(self.spared(entry))

    def cannot_judge(self, err):
        self.complain("could not check what the filters protect on the destination (%s): renamed leftovers there are kept"
                      % reason(err))
        self.extra, self.hold = [], True

    def judge_again(self):
        """--delete-after reads the lists of --cvs-exclude when everything is
        copied, so one that came with this run counts as well. This only takes
        away from what goes: whatever the lists from before have kept stays."""
        if self.dry or not self.extra or not self.options.on("cvs-exclude") or not self.options.on("delete-after"):
            return

        def settle(entry):
            entry.stuck = not entry.goes and not entry.full
            for inner in entry.inside.values():
                settle(inner)
        for entry in self.extra:
            settle(entry)
        try:
            self.ask(self.extra)
        except (OSError, Unsure, RecursionError) as err:
            self.cannot_judge(err)

    def read_entry(self, entry):
        """Fills in what a folder on DST holds."""
        try:
            parent, name = os.path.split(entry.there)
            above = walk_down(self.base, parent, self.mount)
            try:
                self._read_folder(above, name, entry)
            finally:
                os.close(above)
        except OSError as err:
            entry.stuck = True
            self.cannot_enter(entry.there, err)

    def _read_folder(self, above, name, entry):
        try:
            fd = open_folder(name, above, self.mount)
        except OSError as err:
            entry.stuck = True
            return self.cannot_enter(entry.there, err)
        try:
            with os.scandir(fd) as entries:
                found = sorted((e.name, e.is_dir(follow_symlinks=False)) for e in entries)
            for child, is_dir in found:
                inner = entry.inside[child] = self.leftover(entry.real, os.path.join(entry.there, child), is_dir)
                if is_dir and not inner.stuck:
                    self._read_folder(fd, child, inner)
        finally:
            os.close(fd)

    def has_other_names(self, entry):
        return entry.stuck or any(self.unrename(name) != name or self.has_other_names(inner)
                                  for name, inner in entry.inside.items())

    def ask(self, entries):
        """Marks each entry, and what is known to be in it, with what rsync's
        --delete would do to it."""
        if not entries:
            return
        verdicts = [("real", self.rsync_deletes(entries, "real", self.rules))]
        # A rule may also spell a name the way it is on DST: someone who protects
        # a folder that only the drive has copies its name from there. On the
        # way back DST has the real names, and the job's rules, often those of the
        # job in the other direction, mean them.
        second = self.rules
        if self.direction == "to":
            second = [rule for rule in self.rules if about(rule[0]) == "from0" or self.mentions_renamed(rule)]
        if any(about(name) != "from0" for name, _ in second):
            verdicts.append(("there", self.rsync_deletes(entries, "there", second)))

        def decide(entry):
            free = not entry.stuck and (entry.in_the_way or all(getattr(entry, names) in gone for names, gone in verdicts))
            # not a generator: every entry needs its verdict
            entry.goes = all([decide(inner) for inner in entry.inside.values()]) and free
            entry.full = free and not entry.goes
            return entry.goes
        for entry in entries:
            decide(entry)

    def mentions_renamed(self, rule):
        name, value = rule
        text = value or ""
        merge = MERGE_RE.match(text) if name == "filter" else None
        path = value if name in ("exclude-from", "include-from") else merge.group(3) if merge else None
        if path:
            text += b"".join(rule_lines(path, True)).decode("utf-8", "replace")
        return not RENAMED_CHARS.isdisjoint(text)

    def lay_out(self, entries, names, src, dst):
        """Fills the two folders for rsync_deletes(). The names come from DST, so
        none of them is part of a path here: each is made in the open folder it
        belongs to, by walk_down() or add_file(), which take no name that leads
        out of it and follow no link."""
        made = {""}

        def fill(above, path, put, what):          # makes the folder if it is missing: two names may come down to one
            folder = walk_down(above, path, make=True)
            try:
                put(what, folder)
            finally:
                os.close(folder)

        def ignore_file(path, folder):             # --cvs-exclude reads one in every folder, on both sides
            if not self.options.on("cvs-exclude"):
                return
            try:                                   # follows a link, as rsync does
                fd = os.open(os.path.join(path, ".cvsignore"), os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                return
            with open(fd, "rb") as rules_there:
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    data = rules_there.read((1 << 20) + 1)
                    if len(data) > 1 << 20:
                        raise Unsure("“%s” is too long" % os.path.join(path, ".cvsignore"))
                    add_file(".cvsignore", folder, data)

        def parent(rel):                           # a folder both sides have
            path = rel if names == "real" else self.to(rel)
            if path not in made:
                parent(os.path.dirname(rel))
                made.add(path)
                fill(src, path, ignore_file, self.on_src(rel))
                fill(dst, path, ignore_file, os.path.join(self.dst, self.to(rel)))
            return path

        def put_contents(entry, folder):
            ignore_file(os.path.join(self.dst, entry.there), folder)
            for inner in entry.inside.values():
                put(inner, folder)

        def put(entry, folder):
            if entry.real is None:
                return                             # stays, whatever rsync says
            name = os.path.basename(getattr(entry, names))
            if entry.is_dir:
                fill(folder, name, put_contents, entry)
            else:
                add_file(name, folder)

        ignore_file(self.src_base, src)
        ignore_file(self.dst, dst)
        for entry in entries:
            path = parent(os.path.dirname(entry.real))
            fill(dst, path, put, entry)
            if entry.in_the_way:
                fill(src, path, add_file, os.path.basename(getattr(entry, names)))

    def rsync_deletes(self, entries, names, rules):
        """Asks rsync: which of these would --delete remove? They are laid out as
        empty files in a folder of their own, next to a source that only has the
        folders they are in, and a file for each folder that is in the way. A
        folder it would remove if only it were empty is in the answer too."""
        top = self.scratch.folder()
        src, dst = os.path.join(top, "src"), os.path.join(top, "dst")
        sides = []
        try:
            for side in (src, dst):
                os.mkdir(side)
                sides.append(os.open(side, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
            self.lay_out(entries, names, *sides)
        except (FileExistsError, IsADirectoryError, NotADirectoryError):
            raise Unsure("two names come down to one")
        finally:
            for side in sides:
                os.close(side)
        # These add rules of their own: partial files are protected, and safety
        # copies unless the job only has --force
        own_rules = ["delete-excluded", "cvs-exclude", "partial", "partial-dir", "delay-updates"] \
            + ([] if self.backup_dir or not self.options.on(*DELETES) else ["backup", "suffix"])
        verdict = subprocess.run([self.rsync, "-r", "--delete", "--dry-run", "--itemize-changes", "-8"]
                                 + spell(self.options.only(*own_rules) + rules) + ["--", src + "/", dst + "/"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        shutil.rmtree(top, ignore_errors=True)
        # 23: it can't make way because something in the folder has to stay
        if verdict.returncode != 0 and not (verdict.returncode == 23 and any(entry.in_the_way for entry in entries)):
            sys.stderr.write(os.fsdecode(verdict.stderr))
            raise Unsure("rsync exit %d" % verdict.returncode)
        gone = (DELETING_RE.match(line) or PINNED_RE.match(line) for line in verdict.stdout.split(b"\n"))
        return {os.fsdecode(unescape(m.group(2))).rstrip("/") for m in gone if m}

    def spared(self, entry):
        """The topmost paths that have to stay in a folder rsync deletes. It
        doesn't try to delete what is protected, so delete() has to say which
        folders are only there because they are not empty."""
        def any_goes(e):
            return e.goes or any(any_goes(inner) for inner in e.inside.values())
        if not entry.in_the_way and not any_goes(entry):
            if entry.full:
                self.extra.append(entry)
            return [entry.there]
        return [path for inner in entry.inside.values() if not inner.goes for path in self.spared(inner)]

    def rsync_accepts_the_job(self):
        """rsync looks at its options before it does anything. The deletions of
        this file come first, so it is asked beforehand: a job it would refuse
        must not have deleted anything."""
        empty = self.scratch.folder()
        trial = subprocess.run([self.rsync, "--dry-run"] + self.main_options(None, ["log-file"])
                               + ["--", empty + "/", os.path.join(empty, "none") + "/"], stdout=subprocess.DEVNULL)
        if trial.returncode in FINE:
            return True
        self.codes.append(trial.returncode)
        return False

    # ---- deleting

    def delete(self, only_in_the_way=False):
        """Deletes what judge() left in `extra`."""
        rest = []
        for entry in self.extra:
            if only_in_the_way and not entry.in_the_way:
                rest.append(entry)
                continue
            try:
                above = walk_down(self.base, os.path.dirname(entry.there), self.mount)
            except OSError as err:
                self.cannot_enter(os.path.dirname(entry.there) or self.dst, err)
                continue
            try:
                st = os.fstat(above)
                self.sweep(above, os.path.basename(entry.there), entry)
                if self.keep_times and not self.dry:
                    # The folder keeps its time, or rsync would report it as changed
                    os.utime(above, ns=(st.st_atime_ns, st.st_mtime_ns))
            except LimitReached:
                # rsync stops at the limit as well and exits 25
                self.complain("--max-delete=%d reached: renamed leftovers on the destination are kept" % self.max_delete, 25)
                rest = []
                break
            except OSError:
                pass                               # not our folder: its time stays as it is
            finally:
                os.close(above)
        self.extra = rest

    def sweep(self, above, name, entry):
        """Deletes an entry as far as the verdict goes, the deepest things first."""
        if entry.is_dir and entry.inside:
            try:
                fd = open_folder(name, above, self.mount)
            except OSError as err:
                return self.cannot_enter(entry.there, err)
            try:
                for child, inner in entry.inside.items():
                    self.sweep(fd, child, inner)
            finally:
                os.close(fd)
        if entry.full:
            self.say(b"cannot delete non-empty directory: " + shown(entry.real))
        if not entry.goes:
            return
        if entry.in_the_way:                       # empty now: rsync takes it away itself, or make_way()
            self.cleared.add(entry.there)
            return
        if self.max_delete is not None and self.deleted >= self.max_delete:
            raise LimitReached()
        try:
            if self.dry:
                pass
            elif entry.is_dir:
                os.rmdir(name, dir_fd=above)
            else:
                self.put_away(above, name, entry.there)
        except FileNotFoundError:
            return
        except OSError as err:
            if err.errno == errno.ENOTEMPTY:       # filled again in the meantime
                self.say(b"cannot delete non-empty directory: " + shown(entry.real))
            else:
                self.complain("cannot delete “%s”: %s" % (entry.there, reason(err)))
            return
        self.deleted += 1
        self.say(b"*deleting   " + shown(entry.real) + (b"/" if entry.is_dir else b""))

    def say(self, line):
        if not self.quiet:
            out(line + b"\n")

    def put_away(self, above, name, there):
        """Removes something that is not a folder. If the job keeps what it
        replaces or deletes, that is where it goes, under the path it had."""
        if not self.backup or not self.backup_dir and name.endswith(self.suffix):
            return os.unlink(name, dir_fd=above)
        self.copies.append(there + self.suffix)
        if not self.backup_dir:
            return os.rename(name, name + self.suffix, src_dir_fd=above, dst_dir_fd=above)
        folder, copy = self.keep_in(os.path.dirname(there)), name + self.suffix
        while is_folder(os.path.join(self.backup_dir, folder, copy)):
            copy += "~"
        os.makedirs(self.backup_dir, exist_ok=True)
        top = os.open(self.backup_dir, os.O_PATH | os.O_DIRECTORY)
        try:
            place = walk_down(top, folder, make=True)
        finally:
            os.close(top)
        try:
            try:
                os.rename(name, copy, src_dir_fd=above, dst_dir_fd=place)
            except OSError as err:
                if err.errno != errno.EXDEV:
                    raise
                self.copy_away(above, name, place, copy)
                os.unlink(name, dir_fd=above)
        finally:
            os.close(place)

    def keep_in(self, folder):
        """The path below the backup dir for safety copies from `folder` on DST.
        It is the same, unless an older copy is in the way, of a file that had
        the name of this folder. rsync would delete that one, or not even start."""
        kept = ""
        for part in folder.split("/") if folder else []:
            kept = os.path.join(kept, part)
            while is_folder(os.path.join(self.backup_dir, kept)) is False:
                kept += "~"
        return kept

    def copy_away(self, above, name, place, copy):
        """A safety copy on another file system has to be a real copy."""
        st = os.lstat(name, dir_fd=above)
        try:
            os.unlink(copy, dir_fd=place)
        except FileNotFoundError:
            pass
        if stat.S_ISLNK(st.st_mode):
            return os.symlink(os.readlink(name, dir_fd=above), copy, dir_fd=place)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EXDEV, "can't keep a copy of a special file")
        with open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=above), "rb") as old, \
                open(os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=place), "wb") as new:
            shutil.copyfileobj(old, new, 1 << 20)
            new.flush()
            try:
                os.fchmod(new.fileno(), stat.S_IMODE(st.st_mode))
            except OSError:
                pass                               # a drive without permissions
            os.utime(new.fileno(), ns=(st.st_atime_ns, st.st_mtime_ns))
            os.fsync(new.fileno())

    # ---- step 3: the job itself

    def main_options(self, limit, drop=()):
        unsafe, renamed = name_patterns(self.direction)
        # "p": inside a folder that has left SRC as a whole these rules don't
        # count, it goes with everything in it. What has to stay there all the
        # same is named one by one in `shields`.
        protect = "P " if self.hold else "Pp "
        # rsync doesn't leave out an empty folder that is protected. These rules
        # are about what is on DST, so they must not have that effect.
        kept = self.pruned.intersection(self.shields).union(rel for rel in self.pruned if self.looks_renamed(rel))
        rules = self.protect_copies() + ["- " + literal(rel) for rel in self.hidden] + ["H " + literal(rel) for rel in sorted(kept)] \
            + ["P " + literal(path) for path in self.shields + self.kept_folders] \
            + ["-p " + p for p in unsafe] + [protect + p for p in renamed]
        return spell(self.options.without(FILTERS | {"from0", "max-delete"} | set(drop))) \
            + ([] if limit is None else ["--max-delete=%d" % limit]) \
            + ["--from0", "--filter=merge " + self.scratch.file(os.fsencode("\0".join(rules))), "--no-from0"] \
            + spell(self.rules)

    def protect_copies(self):
        """The safety copies this file has just made are new to the main run,
        and it would delete them. rsync's own are made after it has looked."""
        paths = self.copies
        if paths and self.backup_dir:
            parts = os.path.relpath(os.path.realpath(self.backup_dir), os.path.realpath(self.dst)).split("/")
            paths = [] if parts[0] in (".", "..") else ["/".join(parts[:n + 1]) for n in range(len(parts))]
        return ["P " + literal(path) for path in paths]

    def main_run(self):
        limit = self.max_delete
        if limit is not None:
            # One budget for both: what this file has deleted, or still will
            def count(entry):
                return (entry.goes and not entry.in_the_way) + sum(map(count, entry.inside.values()))
            limit = max(0, limit - self.deleted - sum(count(entry) for entry in self.extra))
        # Without a slash rsync would take a new DST for the copy of a folder in
        # which it finds nothing but unsafe names, not for the place to put it.
        dst = os.path.join(self.dst, "") if self.passes and not self.is_file else self.dst
        code, lines = run([self.rsync] + self.main_options(limit) + ["--", self.src, dst])
        self.codes.append(code)
        if IO_ERROR_LINE in lines or self.quiet and code == 23 and not self.options.on("ignore-errors"):
            self.stop_deleting()
        return code in FINE

    def stop_deleting(self):
        if self.extra:
            self.complain("the source could not be read completely: renamed leftovers on the destination are kept")
            self.extra = []

    def back_to_destination(self):
        """Opens DST again after the main run, which may have created it. If the
        path leads somewhere else by now, nothing more is written."""
        if self.base is not None:
            os.close(self.base)
            self.base = None
        try:
            self.base = self.dest.open()
        except OSError as err:
            if err.errno == errno.ENOENT:
                return self.dry or self.make_destination()
            if err.errno in (errno.ELOOP, errno.ENOTDIR, errno.ESTALE):
                self.complain("the destination “%s” is not the folder this run started in any more: the rest is left undone" % self.dst)
            else:
                self.complain("cannot open the destination “%s” (%s): the rest is left undone" % (self.dst, reason(err)))
            return False
        return True

    def make_destination(self):
        """rsync creates the destination only if it has something to put there,
        which is not the case when everything in SRC has an unsafe name."""
        if not self.passes or self.options.on("existing", "ignore-non-existing"):
            return True
        try:
            (os.makedirs if self.options.on("mkpath") else os.mkdir)(self.dst)
            self.base = self.dest.open()
            return True
        except OSError as err:
            self.complain("cannot create the destination “%s”: %s" % (self.dst, reason(err)), 11)
            return False

    # ---- step 4: one pass per unsafe entry

    def pass_options(self, folder, follow=False):
        """The job's options for a pass that writes into `folder` (a path in SRC).
        `follow`: for links --copy-unsafe-links replaces by what they point to.
        rsync copies those, but never removes them from SRC."""
        options = [("copy-links", None)] if follow else []
        for name, value in self.options.without(NOT_IN_A_PASS | (MOVES if follow else frozenset())):
            if name == "backup-dir":               # every pass keeps its files where the job would
                value = os.path.join(self.backup_dir, self.keep_in(self.to(folder)))
            elif name == "temp-dir":
                value = os.path.join(os.path.abspath(self.dst), value)
            elif name == "info":
                value = ",".join(flag for flag in value.split(",") if flag != "progress2")
                if not value:
                    continue
            options.append((name, value))
        return spell(options) + ["--no-recursive", "--dirs"]

    def copy_renamed(self):
        for rel, kind in self.passes:
            if any(rel.startswith(folder + "/") for folder in self.absent):
                continue
            target = self.prepare(rel, kind)
            if target is None:
                if kind == "d":
                    self.absent.add(rel)
                continue
            code = self.copy_folder(rel, target) if kind == "d" else self.copy_file(rel, kind, target)
            self.codes.append(code)
            if code not in FINE:
                return False
        return True

    def prepare(self, rel, kind):
        """The path a pass may write `rel` to, or None if it can't run.

        rsync makes way for a file whatever stands in its place, except for the
        path it is given on the command line: there it follows a symlink, and
        copies a file *into* a folder. So that is looked after here."""
        there, parent, on = self.to(rel), os.path.dirname(rel), self.options.on
        path, name, is_dir = os.path.join(self.dst, there), os.path.basename(there), kind == "d"
        if not os.path.lexists(self.on_src(rel)):
            sys.stderr.write("file has vanished: \"%s\"\n" % os.fsdecode(shown(self.on_src(rel))))
            self.codes.append(24)
            return None
        if not self.is_copied(rel, kind):
            self.say(b"skipping non-regular file \"" + shown(rel) + b"\"")
            return None
        void = None
        if self.dry:                               # an empty folder stands in for what only a real run creates
            self.nowhere = self.nowhere or self.scratch.folder()
            void = os.path.join(self.nowhere, name)
        try:
            if self.base is None:
                raise FileNotFoundError(errno.ENOENT, "there is no destination yet")
            if on("keep-dirlinks"):                # links to folders are meant to be followed
                above = os.open(os.path.join(self.dst, self.to(parent)), os.O_RDONLY | os.O_DIRECTORY)
            else:
                above = walk_down(self.base, self.to(parent), self.mount)
        except OSError as err:
            if self.dry:
                return void                        # its folder is only created by a real run
            if err.errno != errno.ENOENT or not on("existing", "ignore-non-existing"):
                self.complain("cannot copy “%s” to “%s”: %s" % (rel, there, reason(err)))
            return None
        try:
            st = os.fstat(above)
            self.times.setdefault(self.to(parent), (st.st_atime_ns, st.st_mtime_ns))
            return self.make_way(above, name, path, there, rel, kind, is_dir, void)
        except OSError as err:
            self.complain("cannot copy “%s” to “%s”: %s" % (rel, there, reason(err)))
            return None
        finally:
            os.close(above)

    def make_way(self, above, name, path, there, rel, kind, is_dir, void):
        on = self.options.on
        try:
            st = os.lstat(name, dir_fd=above)
        except FileNotFoundError:
            if is_dir:
                if on("existing", "ignore-non-existing"):
                    return None
                if not self.dry:                   # say why it can't be created, and go on with the others
                    os.mkdir(name, dir_fd=above)
                    os.rmdir(name, dir_fd=above)
            return path
        if is_dir:
            fits = stat.S_ISDIR(st.st_mode) or on("keep-dirlinks") and os.path.isdir(path)
        else:
            try:                                   # follows a symlink, as rsync would
                fits = not stat.S_ISDIR(os.stat(path).st_mode)
            except FileNotFoundError:
                fits = True
            except OSError:                        # one that leads in a circle or through a file: rsync would give up
                fits = False
        if fits:
            return path
        if on("ignore-existing"):
            if self.kids.get(rel):                 # rsync can't put them anywhere either
                raise OSError(errno.EEXIST, OTHER_KIND)
            return None
        if kind == "l" and stat.S_ISLNK(st.st_mode) and os.readlink(name, dir_fd=above) == self.link_target(rel):
            if on(*MOVES) and not self.dry:        # up to date, only SRC still has it
                os.unlink(name, dir_fd=above)
                return path
            return None
        if self.dry and there in self.cleared:
            return void
        if kind == "-" and on("max-size", "min-size", "update") or not is_dir and on("existing", "ignore-non-existing"):
            raise OSError(errno.EEXIST, OTHER_KIND)   # it may not be copied at all
        if stat.S_ISDIR(st.st_mode):               # only an empty one makes way, delete() has seen to the rest
            fd = open_folder(name, above, self.mount)
            try:
                if os.listdir(fd):
                    raise OSError(errno.EEXIST, OTHER_KIND)
            finally:
                os.close(fd)
            if not self.dry:
                os.rmdir(name, dir_fd=above)
        elif not self.dry:
            self.put_away(above, name, there)
        if self.dry and on("existing", "ignore-non-existing"):   # rsync would only look for it in the empty folder
            self.say(b"cd+++++++++ " + shown(rel) + b"/")
            return None
        return void or path

    def still_there(self, cargo):
        """The entries of a listing that SRC still has."""
        gone = [rel for rel, _ in cargo if not os.path.lexists(self.on_src(rel))]
        for rel in gone:
            sys.stderr.write("file has vanished: \"%s\"\n" % os.fsdecode(shown(self.on_src(rel))))
        if gone:
            self.codes.append(24)
            gone = set(gone)
            cargo = [item for item in cargo if item[0] not in gone]
        return cargo

    def copy_folder(self, rel, target):
        links, followed = [], []
        for item, kind in self.still_there(self.cargo[rel]):
            if not self.is_copied(item, kind):
                self.say(b"skipping non-regular file \"" + shown(item) + b"\"")
                continue
            if self.dry and self.to(item) in self.cleared:
                # The folder there is only emptied by a real run. A dry one would say that it can't make way.
                self.say(NEW[kind] + shown(item) + (b" -> " + shown(self.link_target(item)) if kind == "l" else b""))
                continue
            # listed as a file or folder although it is a symlink:
            # --copy-unsafe-links wants what it points to
            follow = kind != "l" and self.options.on("copy-unsafe-links") and os.path.islink(self.on_src(item))
            (followed if follow else links).append(item)
        code = self.send(rel, links, target)
        if followed and code in FINE:
            self.codes.append(code)
            code = self.send(rel, followed, target, follow=True)
            self.stays_behind(followed)
        if code == 23:
            self.check_readable(item for item, kind in self.cargo[rel] if kind == "-")
        return code

    def stays_behind(self, links):
        if self.options.on(*MOVES) and not self.dry:
            for rel in links:
                self.complain("“%s” is a link that leads out of the source: what it points to was copied, the link stays" % rel)

    def send(self, root, items, target, follow=False):
        """Copies `items`, paths in SRC below `root`, and the attributes of root
        itself. What is not named is not copied."""
        argv = [self.rsync] + self.pass_options(root, follow)
        stdin = None
        if items:
            # "./" in front makes rsync include the folder itself. Not DST,
            # though, if the job is not about its contents.
            front = b"./" if root or self.contents else b""
            cut = len(root) + 1 if root else 0
            stdin = open(self.scratch.file(b"".join(front + os.fsencode(item[cut:]) + b"\0" for item in items)), "rb")
            argv += ["--relative", "--from0", "--files-from=-"]
        else:
            argv += ["--filter=- *"]
        try:
            return run(argv + ["--", os.path.join(self.on_src(root), ""), os.path.join(target, "")],
                       prefix=shown(root), stdin=stdin, folders=not follow)[0]
        finally:
            if stdin:
                stdin.close()

    def copy_file(self, rel, kind, target):
        follow = kind != "l" and self.options.on("copy-unsafe-links") and os.path.islink(self.on_src(rel))
        argv = [self.rsync] + self.pass_options(os.path.dirname(rel), follow)
        called = shown(rel) + (b" -> " + shown(self.link_target(rel)) if kind == "l" else b"")
        code = run(argv + ["--", self.on_src(rel), target], rename=called)[0]
        if follow and code in FINE:
            self.stays_behind([rel])
        if code == 23 and kind == "-":
            self.check_readable([rel])
        return code

    def check_readable(self, rels):
        """A file that can't be read is an error on the side of the source, and
        after one rsync deletes nothing any more."""
        if self.extra and not self.options.on("ignore-errors") \
                and not all(os.access(self.on_src(rel), os.R_OK) for rel in rels):
            self.stop_deleting()

    # ---- afterwards

    def restore_times(self):
        """A pass changes the time of the folder it writes into. Without the old
        one back, the next run would report the folder as changed."""
        if self.dry or not self.keep_times:
            return
        for folder, times in self.times.items():
            if not folder and not self.contents:
                continue                           # DST itself, which is not part of the job then
            try:
                fd = walk_down(self.base, folder)
            except OSError:
                continue
            try:
                os.utime(fd, ns=times)
            except OSError:
                pass                               # somebody else's folder
            finally:
                os.close(fd)


def run(argv, prefix=None, rename=None, stdin=None, folders=True):
    """Runs rsync and passes its output on. Itemized paths get `prefix` (a pass
    over a folder) or become `rename` (a single file), folders are left out on
    request. Returns the exit code and the remarks in the output that matter here."""
    proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE)
    remarks = set()
    buf = b""
    try:
        while True:
            chunk = proc.stdout.read1(65536)
            buf += chunk
            lines = re.split(rb"([\r\n])", buf)
            if chunk:
                buf = lines.pop()                  # incomplete
            else:
                lines.append(b"")
            for line, end in zip(lines[::2], lines[1::2]):
                if line == IO_ERROR_LINE:
                    remarks.add(line)
                line = rewrite(line, prefix, rename) if folders or line[1:2] != b"d" or not ITEM_RE.match(line) else None
                if line is not None and (line or end):
                    out(line + end)
            if not chunk:
                return proc.wait(), remarks
    except BaseException:
        proc.terminate()
        proc.wait()
        raise


def rewrite(line, prefix, rename):
    if prefix is None and rename is None:
        return line
    if CREATED_RE.match(line):
        return None                                # says where a pass starts, nothing about the job
    m = ITEM_RE.match(line) or rename is None and (DELETING_RE.match(line) or PINNED_RE.match(line))
    if not m:
        return line
    path = m.group(2)
    if rename is not None:
        path = rename
    elif prefix and not path.startswith(b"/"):     # one that does is in the backup dir
        path = prefix + b"/" + (b"" if path in (b"./", b".") else path)
    return m.group(1) + path


class Stopped(BaseException):
    """SIGTERM: the plugin's Stop button."""


STOPPING = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def stop(signum, frame):
    for other in STOPPING:                         # once is enough, the rest is cleaning up
        signal.signal(other, signal.SIG_IGN)
    raise Stopped()


def is_remote(path):
    """As rsync sees it: host:path and rsync://, a colon after a slash is local."""
    return ":" in path.split("/", 1)[0]


def main():
    argv = sys.argv[1:]
    if len(argv) < 2 or argv[0] not in ("to", "from") or "--" not in argv:
        note("usage: safenames.py to|from rsync [OPTIONS...] -- SRC DST")
        return 1
    direction, rsync, end = argv[0], argv[1], argv.index("--")
    paths = argv[end + 1:]
    if len(paths) != 2 or not all(paths):
        note("needs exactly one source and one destination")
        return 1
    if any(map(is_remote, paths)):
        note("works with local folders and drives only")
        return 1
    sys.setrecursionlimit(20000)                   # a path has at most 2048 folders
    for signum in STOPPING:
        signal.signal(signum, stop)
    scratch = Scratch()
    try:
        return Job(direction, rsync, Options(argv[2:end]), *paths, scratch).run()
    except Refused as err:
        note(str(err))
        return 1
    except FileNotFoundError as err:
        if err.filename != rsync:
            raise
        note("cannot run %s: %s" % (rsync, reason(err)))
        return 127
    except Stopped:
        return 20
    finally:
        scratch.remove()


if __name__ == "__main__":
    sys.exit(main())
