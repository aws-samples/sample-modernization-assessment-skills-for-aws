"""Fixed Linux metadata probe. No argv/environ, source bodies, logs or DB queries."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import time


PROBE_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin", "LANG": "C", "LC_ALL": "C",
             "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"}

MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml", "pom.xml", "build.gradle",
             "build.gradle.kts", "packages.config", "Dockerfile", ".python-version", "runtime.txt", ".nvmrc")
PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj")  # .NET project files, found by suffix in the application root
RUNTIMES = ("node", "python", "java", "dotnet", "ruby", "php", "gunicorn", "uvicorn",
            "nginx", "httpd", "apache", "postgres", "mysqld", "redis", "mongod")
MAX_OUTPUT = 20000  # Below SSM's 24,000-character inline stdout limit.
MAX_DEPENDENCIES = 40
# A version or version range; anything else (URLs, paths, git references, credentials in URLs) is dropped.
VERSION_SPEC = re.compile(r"^[0-9A-Za-z.*+!<>=~^ ,_-]{1,40}$")
# .NET target framework monikers of the .NET Framework line (net48 -> 4.8, net472 -> 4.7.2).
NETFX = {"net20": "2.0", "net35": "3.5", "net40": "4.0", "net45": "4.5", "net451": "4.5.1", "net452": "4.5.2", "net46": "4.6",
         "net461": "4.6.1", "net462": "4.6.2", "net47": "4.7", "net471": "4.7.1", "net472": "4.7.2", "net48": "4.8", "net481": "4.8.1"}


def bounded_read(path, limit=65536):
    """Only bounded regular files; final-component symlinks/FIFOs are refused."""
    descriptor = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("not_regular")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("file_limit")
        return data
    finally:
        os.close(descriptor)


def clean(value, limit=200):
    return "".join(c for c in str(value) if c.isprintable())[:limit]


def package_name(value):
    if not isinstance(value, str):
        return None
    match = re.match(r"^([A-Za-z0-9_@][A-Za-z0-9_./@-]{0,150})(?=$|[ \t<>=!~;\[])", value)
    return match.group(1) if match and "://" not in match.group(1) else None


def version_spec(value):
    """The version or range as written ('==1.2.3', '^4.18.0', '1.12.261'), '' when absent or not a plain version."""
    text = str(value or "").strip()
    return text if VERSION_SPEC.match(text) else ""


def manifest_kind(name):
    """The manifest a file name is (Dockerfile.prod counts as a Dockerfile), or None."""
    base = str(name).rsplit("/", 1)[-1]
    if base in MANIFESTS:
        return base
    if re.fullmatch(r"(?i)dockerfile(\.[\w.-]+)?|[\w.-]+\.dockerfile", base):
        return "Dockerfile"
    return "project" if base.endswith(PROJECT_SUFFIXES) else None


def runtime(name, version, source, minimum=False):
    """One runtime declaration; `minimum` marks a lower bound (>=3.10) rather than the version that runs."""
    version = str(version or "").strip()
    if not re.fullmatch(r"\d+(\.\d+){0,2}", version):
        return None
    return dict({"name": name, "version": version[:20], "from": source[:60]}, **({"minimum": True} if minimum else {}))


def framework_moniker(tfm, source):
    """A .NET target framework moniker as a runtime: net48 -> .NET Framework 4.8, net8.0-windows -> .NET 8.0."""
    tfm = str(tfm).strip().lower()
    if tfm in NETFX:
        return runtime(".NET Framework", NETFX[tfm], source)
    match = re.fullmatch(r"v?(4\.\d(?:\.\d)?)", tfm)  # TargetFrameworkVersion v4.7.2 in old-style projects
    if match:
        return runtime(".NET Framework", match.group(1), source)
    match = re.fullmatch(r"(?:netcoreapp|net)(\d+\.\d+)(?:-[a-z0-9.]+)?", tfm)
    return runtime(".NET", match.group(1), source) if match else None


def image_runtime(image):
    """The language runtime a container base image name and tag declare (python:3.12-slim -> Python 3.12), or None."""
    ref = str(image or "").split("@", 1)[0].lower()
    name, _, tag = ref.rpartition(":") if ":" in ref.rsplit("/", 1)[-1] else (ref, "", "")
    last = name.rsplit("/", 1)[-1]
    source = "FROM " + clean(image, 120)
    lead = re.match(r"(\d+(?:\.\d+){0,2})", tag)
    if "/dotnet/framework/" in name + "/":
        return runtime(".NET Framework", (re.match(r"(4\.\d(?:\.\d)?)", tag) or [None, ""])[1], source)
    if "/dotnet/" in name or last == "dotnet":
        return runtime(".NET", (re.match(r"(\d+\.\d+|\d+)", tag) or [None, ""])[1], source)
    if last == "python":
        return runtime("Python", (re.match(r"(\d+\.\d+)", tag) or [None, ""])[1], source)
    if last in ("node", "nodejs"):
        return runtime("Node.js", (re.match(r"(\d+)", tag) or [None, ""])[1], source)
    if last in ("golang", "go"):
        return runtime("Go", (re.match(r"(\d+\.\d+)", tag) or [None, ""])[1], source)
    java = re.search(r"(?:jdk|jre|java|corretto|temurin|openjdk|semeru)-?(1\.8|\d+)\b", tag)
    if last in ("amazoncorretto", "eclipse-temurin", "openjdk", "ibm-semeru-runtimes", "adoptopenjdk", "java", "sapmachine") or java:
        return runtime("Java", java_major(java.group(1) if java else (lead.group(1) if lead else "")), source)
    return None


def java_major(value):
    """'1.8' -> '8', '17' -> '17', '11.0.2' -> '11'."""
    value = str(value or "").strip()
    return value[2:].split(".")[0] if value.startswith("1.") else value.split(".")[0]


def xml_value(text, tag):
    match = re.search(rf"<{tag}>\s*([^<]{{1,80}}?)\s*</{tag}>", text)
    return match.group(1) if match else None


def add_dependency(result, name, version):
    deps = result.setdefault("dependencies", {})
    if name and len(deps) < MAX_DEPENDENCIES and name not in deps:
        deps[clean(name, 150)] = version_spec(version)


def manifest_summary(name, data):
    """Names and versions of what a manifest declares, never its scripts, URLs or other content. XML is read with regular
    expressions only (no parser, so no external entities); TOML with tomllib when the interpreter has it."""
    kind = manifest_kind(name) or name
    result = {"file": clean(str(name).rsplit("/", 1)[-1], 120), "sha256": hashlib.sha256(data).hexdigest()}
    text = data.decode("utf-8")
    runtimes = []
    if kind == "package.json":
        doc = json.loads(text)
        result["package"] = package_name(doc.get("name"))
        version = doc.get("version", "")
        result["version"] = version if isinstance(version, str) and re.fullmatch(r"[0-9][A-Za-z0-9.+-]{0,60}", version) else None
        deps = doc.get("dependencies", {})
        result["dependency_names"] = sorted(k for k in deps if isinstance(k, str) and package_name(k) == k)[:30] if isinstance(deps, dict) else []
        for key in result["dependency_names"]:
            add_dependency(result, key, deps.get(key) if isinstance(deps.get(key), str) else "")
        engines = doc.get("engines") if isinstance(doc.get("engines"), dict) else {}
        spec = str(engines.get("node") or "")
        node = re.search(r"(\d+)", spec)
        runtimes.append(runtime("Node.js", node.group(1) if node else "", "engines.node", minimum=spec.strip().startswith(">")))
    elif kind in {"pyproject.toml", "Cargo.toml"}:
        try:
            import tomllib
            doc = tomllib.loads(text)
            metadata = doc.get("project" if kind == "pyproject.toml" else "package", {})
            result["package"] = package_name(metadata.get("name"))
            deps = metadata.get("dependencies", []) if kind == "pyproject.toml" else doc.get("dependencies", {})
            result["dependency_names"] = [p for v in deps if (p := package_name(v))][:30]
            for item in deps:
                pkg = package_name(item)
                if not pkg:
                    continue
                if isinstance(deps, dict):  # Cargo: name = "1.0" or name = {version = "1.0", ...}
                    value = deps[item]
                    add_dependency(result, pkg, value if isinstance(value, str) else value.get("version", "") if isinstance(value, dict) else "")
                else:  # PEP 508: name[extra]>=1.0; marker
                    add_dependency(result, pkg, re.sub(r"^\[[^\]]*\]", "", item[len(pkg):]).split(";")[0].strip())
            python = (metadata.get("requires-python") or (((doc.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}).get("python") or "")
        except ImportError:
            result["parser_status"] = "tomllib_unavailable"
            python = (re.search(r'(?m)^requires-python\s*=\s*"([^"]{1,40})"', text) or [None, ""])[1]
        if kind == "pyproject.toml":
            found = re.search(r"(3\.\d+)", str(python))
            runtimes.append(runtime("Python", found.group(1) if found else "", "requires-python", minimum=not str(python).strip().startswith("==")))
    elif kind == "requirements.txt":
        result["dependency_names"] = [p for line in text.splitlines() if (p := package_name(line.strip()))][:30]
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            pkg = package_name(line)
            if pkg and not line.startswith("-"):
                add_dependency(result, pkg, re.sub(r"^\[[^\]]*\]", "", line[len(pkg):]).split(";")[0].strip())
    elif kind == "go.mod":
        match = re.search(r"^module ([A-Za-z0-9._/-]{1,180})$", text, re.M)
        result["module"] = match.group(1) if match else None
        go = re.search(r"(?m)^go (\d+\.\d+)", text)
        runtimes.append(runtime("Go", go.group(1) if go else "", "go directive"))
        for mod, version in re.findall(r"(?m)^\s*(?:require\s+)?([A-Za-z0-9][A-Za-z0-9._/-]{2,180})\s+(v[0-9][A-Za-z0-9.+-]{0,40})", text):
            add_dependency(result, mod, version)
    elif kind == "pom.xml":
        body = re.sub(r"(?s)<!--.*?-->", "", text)
        props = dict(re.findall(r"<([A-Za-z0-9_.-]{1,80})>\s*([^<${}]{1,60}?)\s*</\1>", (re.search(r"(?s)<properties>(.*?)</properties>", body) or [None, ""])[1]))
        resolve = lambda v: props.get(v[2:-1], "") if v and v.startswith("${") else (v or "")  # noqa: E731
        java = next((resolve(v) for v in (props.get("java.version"), props.get("maven.compiler.release"), props.get("maven.compiler.source"),
                                          xml_value(body, "release"), xml_value(body, "source")) if v and resolve(v)), "")
        runtimes.append(runtime("Java", java_major(java), "pom.xml java version"))
        parent = re.search(r"(?s)<parent>(.*?)</parent>", body)
        for block in ([parent.group(1)] if parent else []) + re.findall(r"(?s)<dependency>(.*?)</dependency>", body):
            group, artifact = xml_value(block, "groupId"), xml_value(block, "artifactId")
            if group and artifact:
                add_dependency(result, f"{group}:{artifact}", resolve(xml_value(block, "version")))
    elif kind in {"build.gradle", "build.gradle.kts"}:
        java = (re.search(r"JavaLanguageVersion\.of\((\d+)\)|jvmToolchain\((\d+)\)", text)
                or re.search(r"sourceCompatibility\s*=\s*['\"]?(?:JavaVersion\.VERSION_)?([0-9_.]+)", text))
        value = next((g for g in java.groups() if g), "") if java else ""
        runtimes.append(runtime("Java", java_major(value.replace("_", ".")), "Gradle Java version"))
        for group, artifact, version in re.findall(r"(?m)^\s*(?:implementation|api|compile|runtimeOnly|compileOnly)\s*\(?\s*['\"]([\w.-]+):([\w.-]+):([\w.+-]+)['\"]", text):
            add_dependency(result, f"{group}:{artifact}", version)
    elif kind == "project":
        for tfm in re.split(r"[;\s]+", xml_value(text, "TargetFrameworks") or xml_value(text, "TargetFramework") or xml_value(text, "TargetFrameworkVersion") or ""):
            runtimes.append(framework_moniker(tfm, "TargetFramework") if tfm else None)
        for package, version, nested in re.findall(r"<PackageReference\s+Include=\"([^\"]{1,150})\"(?:\s+Version=\"([^\"]{0,40})\")?"
                                                   r"(?:\s*>\s*<Version>([^<]{0,40})</Version>)?", text):
            add_dependency(result, package, version or nested)
    elif kind == "packages.config":
        for package, version, tfm in re.findall(r"<package\s+id=\"([^\"]{1,150})\"\s+version=\"([^\"]{0,40})\"(?:\s+targetFramework=\"([^\"]{0,20})\")?", text):
            add_dependency(result, package, version)
            if tfm and not runtimes:
                runtimes.append(framework_moniker(tfm, "packages.config targetFramework"))
    elif kind == "Dockerfile":
        stages, images, final = {}, [], None
        for image, alias in re.findall(r"(?im)^[ \t]*FROM[ \t]+(?:--platform=\S+[ \t]+)?(\S+)(?:[ \t]+AS[ \t]+(\S+))?", text):
            base = stages.get(image.lower(), image)  # FROM <earlier stage> runs on that stage's base image
            if image.lower() not in stages:
                images.append(clean(image, 160))
            if alias:
                stages[alias.lower()] = base
            final = base
        result["base_images"] = images[:6]
        runtimes.append(image_runtime(final) if final else None)
    elif kind in {".python-version", "runtime.txt", ".nvmrc"}:
        match = re.search(r"(\d+(?:\.\d+){0,2})", text.strip().splitlines()[0] if text.strip() else "")
        value = match.group(1) if match else ""
        if kind == ".nvmrc":
            runtimes.append(runtime("Node.js", value.split(".")[0], ".nvmrc"))
        else:
            runtimes.append(runtime("Python", ".".join(value.split(".")[:2]), kind))
    runtimes = [r for r in runtimes if r]
    if runtimes:
        result["runtimes"] = runtimes[:6]
    return result


def inspect_root(root, processes):
    root = Path(root).resolve()
    if str(root) == "/" or root.parts[1:2] in [("proc",), ("sys",), ("dev",)]:
        raise ValueError("resolved_root_not_allowed")
    result = {"root": clean(root, 400), "status": "observed", "manifests": [],
              "running_pids_with_matching_cwd": [p["pid"] for p in processes if p.get("cwd") == str(root)],
              "code_identity": "deployed_tree_only; not proof of code loaded by process"}
    if not root.is_dir():
        result["status"] = "unavailable"
        return result
    projects = []  # .NET project files, named by the application, found by suffix
    try:
        entries = []
        with os.scandir(root) as iterator:
            for number, entry in enumerate(iterator):
                if number >= 100:
                    result["directory_listing_limited"] = True
                    break
                if entry.is_file(follow_symlinks=False) and entry.name.endswith((".jar", ".war", ".dll", ".py", ".js", ".mjs")):
                    entries.append(clean(entry.name))
                if entry.name.endswith(PROJECT_SUFFIXES) and len(projects) < 2 and re.fullmatch(r"[\w.-]{1,100}", entry.name):
                    projects.append(entry.name)
        result["entry_file_names"] = entries[:20]
        if len(entries) > 20:
            result["directory_listing_limited"] = True
    except OSError:
        result["directory_listing_status"] = "unavailable"
    for name in MANIFESTS + tuple(sorted(projects)):
        path = root / name
        if not path.exists() and not path.is_symlink():
            continue
        try:
            if not path.resolve().is_relative_to(root):
                raise ValueError("outside_root")
            result["manifests"].append(manifest_summary(name, bounded_read(path)))
        except (OSError, ValueError, TypeError, AttributeError, UnicodeDecodeError):
            result["manifests"].append({"file": name, "status": "unreadable_or_unsupported"})
            result["status"] = "partial"
    git = root / ".git"
    if git.is_dir() and not git.is_symlink():
        try:
            head = bounded_read(git / "HEAD", 512).decode().strip()
            commit = head
            if head.startswith("ref: refs/heads/"):
                ref = head[5:]
                if not re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]+", ref) or ".." in Path(ref).parts:
                    raise ValueError("invalid_ref")
                result["git_branch"] = ref[len("refs/heads/"):]
                ref_file = git / ref
                if not ref_file.resolve().is_relative_to(git.resolve()):
                    raise ValueError("ref_outside_root")
                commit = bounded_read(ref_file, 128).decode().strip()
            result["git_commit"] = commit if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) else None
        except (OSError, ValueError):
            result["git_status"] = "unavailable_or_packed_ref"
    elif git.exists():
        result["git_status"] = "external_worktree_or_symlink_not_read"
    if result.get("directory_listing_limited"):
        result["status"] = "partial"
    return result


def command_rows(run, limit=30):
    """`run` performs one fixed, read-only command (static argv written at the call site, PROBE_ENV, 4 s timeout)."""
    try:
        response = run()
        if response.returncode:
            return {"status": "unavailable", "items": []}
        lines = response.stdout.splitlines()
        return {"status": "partial" if len(lines) > limit else "observed",
                "items": lines[:limit]}
    except (OSError, subprocess.SubprocessError):
        return {"status": "unavailable", "items": []}


def probe(config, proc_root=Path("/proc")):
    started = time.monotonic()
    result = {"schema_version": "1.0", "platform": platform.system(),
              "collector": "moda-host-metadata-v1", "status": "observed",
              "processes": [], "services": {"status": "not_checked", "items": []},
              "containers": {"status": "not_checked", "items": []}, "applications": [], "limitations": []}
    if platform.system() != "Linux" or sys.version_info < (3, 9):
        result.update(status="unsupported")
        return result
    result["kernel"] = platform.release()
    result["effective_uid"] = os.geteuid()
    try:
        os_release = bounded_read("/etc/os-release", 8192).decode()
        result["os_release"] = {k: clean(v.strip('"')) for line in os_release.splitlines()
                                if "=" in line for k, v in [line.split("=", 1)] if k in ("NAME", "VERSION_ID")}
    except (OSError, ValueError):
        result["os_release"] = None
    missing = 0
    try:
        pids = sorted(int(p.name) for p in proc_root.iterdir() if p.name.isdigit())
        if len(pids) > 500:
            result["limitations"].append("process_scan_limit")
        for pid in pids[:500]:
            if time.monotonic() - started > 12:
                result["limitations"].append("probe_time_limit")
                break
            base = proc_root / str(pid)
            try:
                name = clean(bounded_read(base / "comm", 256).decode().strip(), 80)
                row = {"pid": pid, "name": name}
                for key in ("exe", "cwd"):
                    try:
                        row[key] = clean(os.readlink(base / key), 400)
                    except OSError:
                        missing += 1
                result["processes"].append(row)
            except (OSError, ValueError):
                missing += 1
        result["processes"].sort(key=lambda p: (not any(n in p["name"].lower() for n in RUNTIMES), p["pid"]))
        if len(result["processes"]) > 50:
            result["limitations"].append("process_output_limit")
            result["processes"] = result["processes"][:50]
    except OSError:
        result["limitations"].append("proc_unavailable")
    if missing:
        result["limitations"].append("process_fields_unavailable_or_exited")
    if Path("/usr/bin/systemctl").exists():
        services = command_rows(lambda: subprocess.run(["/usr/bin/systemctl", "list-units", "--type=service", "--state=running",  # nosec B603 B607 - static argv
                                                        "--no-legend", "--plain", "--no-pager"], capture_output=True, text=True, env=PROBE_ENV, timeout=4))
        result["services"] = {"status": services["status"], "items": [
            {"unit": clean(fields[0]), "active": clean(fields[2]), "sub": clean(fields[3])}
            for line in services["items"] if len(fields := line.split()) >= 4]}
    docker = any(Path(p).is_file() for p in ("/usr/bin/docker", "/usr/local/bin/docker"))  # resolved through PROBE_ENV's PATH
    if docker and Path("/var/run/docker.sock").exists():
        raw = command_rows(lambda: subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", "ps", "--format",  # nosec B603 B607 - static argv
                                                   '{"id":"{{.ID}}","image":"{{.Image}}","name":"{{.Names}}","state":"{{.State}}"}'],
                                                  capture_output=True, text=True, env=PROBE_ENV, timeout=4))
        rows = []
        for line in raw["items"]:
            try:
                d = json.loads(line)
                rows.append({k: clean(d.get(k, "")) for k in ("id", "image", "name", "state")})
            except ValueError:
                raw["status"] = "partial"
        result["containers"] = {"status": raw["status"], "items": rows}
    for root in config.get("app_roots", [])[:8]:
        try:
            result["applications"].append(inspect_root(root, result["processes"]))
        except (OSError, ValueError):
            result["applications"].append({"root": clean(root, 400), "status": "unavailable"})
    if not config.get("app_roots"):
        result["limitations"].append("application_roots_not_requested")
    if any(r.get("status") != "observed" for r in result["applications"]):
        result["limitations"].append("application_metadata_incomplete")
    if result["services"]["status"] != "observed" or result["containers"]["status"] != "observed":
        result["limitations"].append("service_or_container_coverage_incomplete")
    if result["limitations"]:
        result["status"] = "partial"
    # Preserve a valid JSON document when lists exceed inline transport capacity.
    while len(json.dumps(result, ensure_ascii=True).encode()) > MAX_OUTPUT:
        result["status"] = "partial"
        if "output_size_limit" not in result["limitations"]:
            result["limitations"].append("output_size_limit")
        if result["processes"]:
            result["processes"].pop()
        elif result["applications"]:
            result["applications"].pop()
        elif result["containers"]["items"]:
            result["containers"]["items"].pop()
        elif result["services"]["items"]:
            result["services"]["items"].pop()
        else:
            raise ValueError("output_limit")
    return result


if __name__ == "__main__":
    try:
        CONFIG  # noqa: B018 - defined by the two lines inspect_host.payload() prepends to this file
    except NameError:
        CONFIG = {}
    print(json.dumps(probe(CONFIG), ensure_ascii=True))
