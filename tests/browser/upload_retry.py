"""Exercise browser retries against Django, without a running OMERO or external requests."""

from contextlib import contextmanager
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
from django.core.wsgi import get_wsgi_application
from django.http import FileResponse, JsonResponse
from django.shortcuts import render
from django.test import override_settings
from django.urls import path
from django.views.decorators.csrf import ensure_csrf_cookie
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "omeroweb_import"
STATIC = PLUGIN / "static" / PLUGIN.name
PREFIX = "lab/upload/"
sys.path.insert(0, str(ROOT))
# Use the unit suite's gateway stubs but the actual template, middleware,
# upload handlers, disk storage and job state transitions.
importlib.import_module("conftest")
view = importlib.import_module("omeroweb_import.views.index_view")
core = importlib.import_module("omeroweb_import.views.core_functions")
preferences = importlib.import_module("omeroweb_import.views.user_settings_view")


class UploadSite:
    """Loopback-only fixtures with response loss injected *after* persistence."""

    def __init__(self):
        """Inputs: none. Output: synthetic account, call history and gateway."""
        self.starts = []
        self.chunks = []
        self.dispatched = []
        self.saved = {}
        self.conn = SimpleNamespace(
            getEventContext=lambda: SimpleNamespace(groupId=12, groupName="Group")
        )

    def settings(self, request):
        """Inputs: request. Output: settings saved for the synthetic account."""
        request.user = SimpleNamespace(username="test")
        return preferences.save_settings(request, conn=self.conn)

    def persist(self, username, settings):
        """Inputs: account and payload. Output: captured settings for a later visit."""
        assert username == "test"
        self.saved = dict(settings)

    def start(self, request):
        """Inputs: actual browser JSON. Output: first accepted response lost."""
        self.starts.append(request.body)
        result = view._start_upload(request, self.conn)
        if result.status_code == 200 and len(self.starts) == 1:
            return JsonResponse({}, status=502)
        return result

    def files(self, request, job_id):
        """Inputs: multipart body. Output: drop the first final confirmation."""
        result = view._upload_files(request, job_id, self.conn)
        if request.POST.get("upload_mode") == "chunked":
            self.chunks.append(
                (int(request.POST["chunk_start"]), request.POST["chunk_sha256"])
            )
            if result.status_code == 200 and len(self.chunks) == 2:
                return JsonResponse({}, status=504)
        return result


site = UploadSite()


@ensure_csrf_cookie
def upload_page(request):
    """Inputs: page request. Output: real import template in a path-prefixed deployment."""
    return render(
        request,
        "omeroweb_import/index.html",
        {
            "user_id": 321,
            "saved_preferences": site.saved,
            "special_methods_enabled": True,
            "upload_batch_files": 2,
            "projects": [],
            "upload_enabled": True,
            "upload_start_url": f"/{PREFIX}start/",
            "project_list_url": f"/{PREFIX}projects/",
        },
    )


def static_asset(_request, name):
    """Inputs: whitelisted asset name. Output: the original asset from this checkout."""
    return FileResponse((STATIC / name).open("rb"))


def support(_request, **_kwargs):
    """Inputs: auxiliary view call. Output: no projects, finished job or saved settings."""
    return JsonResponse(
        {
            "ok": True,
            "status": "done",
            "compatibility_status": "compatible",
            "projects": [],
            "is_root_user": False,
            "settings": {},
        }
    )


urlpatterns = [
    path(PREFIX, upload_page),
    path(PREFIX + "start/", site.start),
    path(PREFIX + "upload/<str:job_id>/", site.files, name="omeroweb_import_files"),
    path(PREFIX + "root-status/", support, name="omeroweb_import_root_status"),
    path(PREFIX + "help/", support, name="omeroweb_import_help"),
    path(PREFIX + "projects/", support),
    path(PREFIX + "special-method-settings/load/", support),
    path(PREFIX + "special-method-settings/save/", support),
    path(PREFIX + "user-settings/save/", site.settings),
    *[
        path(
            PREFIX + operation + "/<str:job_id>/",
            support,
            name="omeroweb_import_" + operation,
        )
        for operation in ("status", "prune", "confirm", "import_step")
    ],
    *[
        path("lab/static/omeroweb_import/" + name, static_asset, {"name": name})
        for name in ("upload.js", "upload_transport.js", "styles.css")
    ],
]


@contextmanager
def serve(root):
    """Inputs: disposable directory. Output: CSRF-enabled application on a private port."""
    jobs, files = root / "jobs", root / "uploads"
    jobs.mkdir()
    files.mkdir()
    paths = {"_get_jobs_root": lambda: jobs, "_get_upload_root": lambda: files}
    with (
        override_settings(
            ALLOWED_HOSTS=["127.0.0.1"],
            ROOT_URLCONF=__name__,
            MIDDLEWARE=["django.middleware.csrf.CsrfViewMiddleware"],
            STATIC_URL="/lab/static/",
            TEMPLATES=[
                {
                    "BACKEND": "django.template.backends.django.DjangoTemplates",
                    "DIRS": [
                        PLUGIN / "templates",
                        ROOT / "omero_plugin_common/templates",
                    ],
                }
            ],
        ),
        patch.object(preferences, "save_user_settings", site.persist),
        patch.multiple(core, **paths),
        patch.multiple(
            view,
            **paths,
            _special_methods_enabled=lambda: True,
            current_username=lambda *_: "test",
            _resolve_omero_host_port=lambda _: ("server", 4064),
            _prepare_uploaded_job_for_request_path_import=lambda _id, job, _conn: (
                job,
                None,
            ),
            _start_import_thread=site.dispatched.append,
        ),
        ThreadedWSGIServer(("127.0.0.1", 0), WSGIRequestHandler) as server,
    ):
        server.set_app(get_wsgi_application())
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/{PREFIX}"
        finally:
            server.shutdown()
            worker.join()


def digest(path):
    """Inputs: file path. Output: bounded-memory content digest."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def exercise_preferences(browser, url):
    """The real settings POST must carry CSRF and survive an empty browser profile.

    Inputs: Django upload page. Output: confirmed settings persist to a fresh profile.
    """
    for expected in ("2", "7"):
        page = browser.new_page()
        page.set_default_timeout(6000)
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if urlparse(route.request.url).netloc == urlparse(url).netloc
                else route.abort()
            ),
        )
        page.goto(url)
        page.locator("#settings_menu_btn").click()
        page.locator("#user_settings_btn").click()
        batch = page.locator("#user_setting_batch_size")
        expect(batch).to_have_value(expected)
        if expected == "2":
            batch.fill("7")
            with page.expect_response("**/user-settings/save/") as result:
                page.locator("#user_settings_save").click()
            assert result.value.status == 200, result.value.status
            expect(page.locator("#user-settings-overlay")).to_be_hidden()
            assert site.saved["uploadBatchFiles"] == 7
        page.close()


def exercise_page(browser, root, url):
    """Inputs: Django fixture and file over 50 MiB. Output: exact data, one import."""
    source = root / "stack.tif"
    with source.open("wb") as stream:
        stream.write(b"synthetic prefix")
        stream.seek(51 * 1024 * 1024)
        stream.write(b"distinct last chunk")
    page = browser.new_page()
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.route(
        "**/*",
        lambda route: (
            route.continue_()
            if urlparse(route.request.url).netloc == urlparse(url).netloc
            else route.abort()
        ),
    )
    page.goto(url)
    assert not problems, problems
    page.locator("#file-input").set_input_files(source)
    page.locator("#upload-btn").click()
    expect(page.locator("#status")).to_contain_text("Import complete.", timeout=60000)
    assert not problems, problems
    assert len(site.starts) == 2 and site.starts[0] == site.starts[1]
    key = json.loads(site.starts[0])["client_upload_id"]
    assert re.fullmatch(r"v2-[0-9a-f]{32}", key)
    assert len(site.dispatched) == 1
    assert len(site.chunks) == 3 and site.chunks[1] == site.chunks[2]
    assert [start for start, _ in site.chunks] == [
        0,
        32 * 1024 * 1024,
        32 * 1024 * 1024,
    ]
    job_id = site.dispatched[0]
    entry = core._load_job(job_id)["files"][0]
    assert digest(root / "uploads" / job_id / entry["staged_path"]) == digest(source)
    assert len(list((root / "jobs").glob("*.json"))) == 1
    page.close()


def exercise_pending_selection(page, job, statuses, paused):
    """Inputs: a restored job. Output: delayed results never replace new file validation."""
    page.locator("#special_upload_input").click()
    page.locator('#special_upload_dropdown [data-value="sem_edx_spectra"]').click()
    for result, progress in (
        ({"status": "done"}, "Import complete."),
        ({"status": "error", "errors": ["Bad series"]}, "completed with errors"),
        ({"status": "importing"}, "Importing"),
        (503, "Waiting for import status"),
        (403, "Status unavailable"),
    ):
        # Restore a real persisted entry, holding its first reply until the
        # next selection owns the status line.
        page.evaluate("j => {clearImportState(); registerImportJob(j, true)}", job)
        statuses.append(None)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#special_upload")).to_have_value("sem_edx_spectra")
        page.locator("#file-input").set_input_files(
            {"name": "new.tif", "mimeType": "image/tiff", "buffer": b"next"}
        )
        expected = "Each folder needs at least one image and one TXT file."
        expect(page.locator("#status.error")).to_have_text(expected)
        assert not statuses and len(paused) == 1
        route = paused.pop()
        if isinstance(result, int):
            route.fulfill(status=result, json={"ok": False})
        else:
            route.fulfill(json={"ok": True, **result})
        page.wait_for_function("() => !importPollInFlight")
        expect(page.locator("#progress-text")).to_contain_text(progress)
        assert page.locator("#status.error").all_text_contents() == [expected]
        assert page.locator("#file-input").evaluate("el => el.files.length") == 1
        if result == 403:
            review = page.locator("#review-import-btn")
            expect(review).to_have_text("Check status")
            statuses.append(503)
            review.click()
            expect(page.locator("#progress-text")).to_contain_text(
                "Import review failed"
            )
            expect(page.locator("#status.error")).to_have_text(expected)
            statuses.append({"status": "done"})
            review.click()
            expect(page.locator("#progress-text")).to_have_text("Import complete.")
            expect(page.locator("#status.error")).to_have_text(expected)
            expect(review).to_be_hidden()
            assert not statuses
        if isinstance(result, dict) and result["status"] == "error":
            expect(page.locator("#progress-log")).to_contain_text("Bad series")


def exercise_handoff(browser, url):
    """Inputs: delayed launch and explicit confirmation. Output: no premature import claim."""
    page = browser.new_page(viewport={"width": 390, "height": 820})
    issues = []
    page.on("pageerror", lambda error: issues.append(str(error)))
    statuses = []
    paused = []
    confirmations = []

    def respond(route):
        """Inputs: browser request. Output: realistic transitions for one upload."""
        request = route.request
        path = urlparse(request.url).path
        if urlparse(request.url).netloc != urlparse(url).netloc:
            route.abort()
        elif path == f"/{PREFIX}status/fixture/":
            assert request.method == "POST" and request.headers.get("x-csrftoken")
            row = statuses.pop(0)
            if row is None:
                paused.append(route)
            elif isinstance(row, int):
                route.fulfill(status=row, json={"ok": False, "error": "Unavailable"})
            else:
                route.fulfill(json={"ok": True, **row})
        elif path == f"/{PREFIX}confirm/fixture/":
            confirmations.append(request.method)
            route.fulfill(json={"ok": True, "status": "ready"})
        else:
            route.continue_()

    page.route("**/*", respond)
    page.goto(url)
    job = {
        "job_id": "fixture",
        "status_url": url + "status/fixture/",
        "confirm_url": url + "confirm/fixture/",
        "totalBytes": 10,
    }
    waiting = {"status": "checking", "compatibility_status": "compatible"}
    unclaimed = {"status": "ready", "import_accepted": False}
    accepted = {"status": "ready", "import_accepted": True}
    question = {
        "status": "awaiting_confirmation",
        "incompatible_files": ["review.tif"],
        "confirmation_required": True,
    }
    statuses.extend([waiting, unclaimed, accepted])
    page.evaluate(
        """() => {document.getElementById("compatibility_toggle").checked=false}"""
    )
    proceed = page.evaluate("j => ensureCompatibilityBeforeImport(j, [])", job)
    assert proceed["proceed"] and not statuses, (
        "Detached before the worker accepted the job"
    )
    statuses.extend([question, unclaimed, {"status": "importing"}])
    page.evaluate(
        """j => {window.response=ensureCompatibilityBeforeImport(j, [])}""", job
    )
    expect(page.locator("#compatibility-yes-btn")).to_be_visible(timeout=3000)
    assert not confirmations
    page.locator("#compatibility-yes-btn").click()
    assert page.evaluate("() => window.response.then(x=>x.proceed)")
    assert confirmations == ["POST"] and not statuses
    statuses.extend([503, {"status": "done"}])
    assert page.evaluate(
        "j => ensureCompatibilityBeforeImport(j, []).then(x=>x.proceed)", job
    )
    assert not statuses
    review = page.locator("#review-import-btn")
    for failure in (403, {"status": "unexpected"}):
        statuses.append(failure)
        assert page.evaluate(
            "j=>startAndTrackImport(j,[]).then(()=>false,()=>true)", job
        )
        expect(review).to_have_text("Check status")
        assert not statuses
        statuses.append({"status": "done"})
        review.click()
        expect(page.locator("#status")).to_contain_text("Import complete.")
        assert not statuses
    statuses.append({"status": "error", "errors": ["Import failed"]})
    assert page.evaluate("j=>startAndTrackImport(j,[]).then(()=>false,()=>true)", job)
    assert page.evaluate("() => !hasActiveImport()") and not statuses
    expect(page.locator("#status")).to_contain_text("Import failed")

    statuses.extend([waiting] * 6 + [unclaimed])
    assert page.evaluate("j=>startAndTrackImport(j,[])", job)
    page.wait_for_function("() => !importPollInFlight")
    assert not statuses
    expect(page.locator("#status")).to_contain_text("Keep this page open")
    statuses.append(question)
    page.reload()
    page.wait_for_function("() => !importPollInFlight")
    assert not statuses and confirmations == ["POST"]
    expect(review).to_be_visible()
    statuses.append(question)
    review.click()
    expect(page.locator("#compatibility-no-btn")).to_be_visible(timeout=3000)
    page.locator("#compatibility-no-btn").click()
    expect(review).to_be_enabled()
    assert not statuses and confirmations == ["POST"]
    expect(page.locator("#cancel-import-btn")).to_have_text("Stop tracking")
    page.locator("#cancel-import-btn").click()
    assert not page.evaluate("() => hasActiveImport()")
    expect(page.locator("#status")).to_contain_text("tracking")
    exercise_pending_selection(page, job, statuses, paused)
    assert not issues, issues
    page.close()


def exercise_transport(browser, url):
    """Inputs: non-secure origin with stubbed HTTP. Output: bounded retries and cancellation."""
    page = browser.new_page(viewport={"width": 390, "height": 820})
    calls = []
    # Use the test server's protocol, but a reserved, non-loopback origin. All
    # responses below are local fixtures, including top-level navigation.
    origin = urlparse(url)._replace(netloc="upload.test", path="/")

    def respond(route):
        """Inputs: intercepted synthetic request. Output: no external network traffic."""
        target = urlparse(route.request.url)
        assert target.netloc == origin.netloc
        uri = target.path
        if uri == "/":
            route.fulfill(content_type="text/html", body="<title>LSM</title>")
            return
        calls.append(uri)
        if uri == "/network":
            route.abort()
        elif uri == "/busy":
            route.fulfill(status=503, headers={"Retry-After": "30"}, json={"ok": False})
        elif uri == "/chunk":
            assert b"chunk_sha256" not in route.request.post_data_buffer
            route.fulfill(json={"ok": True})
        else:
            route.fulfill(status=int(uri[1:]), json={"ok": False})

    page.route("**/*", respond)
    page.goto(origin.geturl())
    page.add_script_tag(path=str(STATIC / "upload_transport.js"))
    assert not page.evaluate("window.isSecureContext")
    result = page.evaluate("""async () => {
        const create = () => new window.OmeroUploadTransport({
            setHeaders: () => {}, parse: (raw) => raw ? JSON.parse(raw) : {},
            failure: () => 'rejected', timeout: 5000,
        });
        const file = new File(['abc'], 'cell.tif');
        const ok = await create().chunk('/chunk', file, 'cell.tif', 0, 3, () => {});
        const attempts = await Promise.allSettled([
            ...[400,403,404,405,409,413,500].map(code => create().start('/'+code, {})),
            create().batch('/502', new FormData()), create().start('/network', {}),
            create().start('/busy', {}),
            create().start('/503', {}), create().start('https://elsewhere.test/', {}),
        ]);
        return [ok.ok, ...attempts.map(item => item.status)];
    }""")
    assert result == [True] + ["rejected"] * 12
    assert sorted(calls) == sorted(
        [
            "/chunk",
            "/busy",
            "/400",
            "/403",
            "/404",
            "/405",
            "/409",
            "/413",
            "/500",
            "/502",
            "/network",
            "/network",
            "/503",
            "/503",
        ]
    )
    calls.clear()
    page.evaluate("""() => {
        const create = () => new OmeroUploadTransport({
            setHeaders: () => {}, parse: JSON.parse, failure: () => 'error', timeout: 5000,
        });
        window.operation = create();
        window.result = operation.start('/504', {}).catch(error => error.name);
        window.independent = create().start('/503', {}).catch(error => error.message);
        const canceled = create();
        canceled.cancel();
        window.early = canceled.start('/busy', {}).catch(error => error.name);
    }""")
    page.wait_for_function(
        "performance.getEntriesByName(location.origin + '/504').length > 0"
    )
    assert (
        page.evaluate("() => { operation.cancel(); return window.result; }")
        == "AbortError"
    )
    assert page.evaluate("window.early") == "AbortError"
    assert page.evaluate("window.independent") == "error"
    assert sorted(calls) == ["/503", "/503", "/504"]
    page.close()


def exercise_spectrum_mapping(browser, root, url):
    """Inputs: repeated basenames, exact and title matches. Output: chosen owners and bounded reads."""
    folder = root / "Spectra"
    for subdir in ("single", "mixed"):
        (folder / subdir).mkdir(parents=True)
    for name in (
        "single/Field.tif",
        "mixed/Zinc electron.tif",
        "mixed/Copper electron.tif",
    ):
        (folder / name).write_bytes(b"synthetic-image")
    for name in ("single/a.txt", "mixed/a.txt", "mixed/Copper electron.txt"):
        with (folder / name).open("wb") as file:
            file.write(b"#TITLE : Zinc Spectrum 3\r\n#SPECTRUM :\r\n")
            file.write(b"0.525,420\n" * 120000)

    page = browser.new_page()
    page.set_default_timeout(10000)
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.route(
        "**/*",
        lambda route: (
            route.continue_()
            if urlparse(route.request.url).netloc == urlparse(url).netloc
            else route.abort()
        ),
    )
    page.goto(url)
    page.evaluate("""() => {
        window.titleReads = [];
        const text = Blob.prototype.text;
        Blob.prototype.text = function () {
            window.titleReads.push(this.size);
            return text.call(this);
        };
    }""")
    page.locator("#special_upload_input").click()
    page.locator('#special_upload_dropdown [data-value="sem_edx_spectra"]').click()
    page.locator("#folder-input").set_input_files(folder)
    step = page.locator("#next-step-btn")
    step.click()
    zinc = page.locator(".sem-edx-file-row").filter(has_text="Zinc electron.tif")
    copper = page.locator(".sem-edx-file-row").filter(has_text="Copper electron.tif")
    expect(zinc.locator(".sem-edx-appended-label")).to_have_text("a.txt")
    expect(copper.locator(".sem-edx-appended-label")).to_have_text(
        "Copper electron.txt"
    )
    expect(page.locator(".sem-edx-appended-label")).to_have_count(3)
    reads = page.evaluate("window.titleReads")
    assert len(reads) == 1 and 0 < reads[0] <= 65536, reads

    page.locator('label[for="sem_edx_mode_manual"]').click()
    zinc.get_by_label("Remove a.txt").click()
    step.click()
    step.click()
    confirm = page.locator("#sem_edx_confirm-message")
    expect(confirm).to_contain_text("2 of 3 TXT files")
    expect(confirm).to_contain_text("will not be attached")
    page.locator("#sem_edx_confirm-no-btn").click()
    page.locator("#previous-step-btn").click()
    expect(zinc.locator(".sem-edx-appended-label")).to_have_count(0)
    copper.locator(".sem-edx-appended-select").last.select_option("a.txt")
    copper.get_by_label("Append txt").click()
    step.click()
    step.click()
    expect(confirm).to_contain_text("3 of 3 TXT files")
    expect(confirm).not_to_contain_text("will not be attached")
    page.route(
        "**/start/",
        lambda route: route.fulfill(
            status=409, json={"error": "Source selection changed."}
        ),
        times=1,
    )
    with page.expect_request("**/start/") as rejected:
        page.locator("#sem_edx_confirm-yes-btn").click()
    expect(page.locator("#status.error")).not_to_be_empty()
    expect(page.locator("#sem_edx_mode_manual")).to_be_checked()
    step.click()
    with page.expect_request("**/start/") as start:
        page.locator("#sem_edx_confirm-yes-btn").click()
    expected = {
        "Spectra/single/Field.tif": ["Spectra/single/a.txt"],
        "Spectra/mixed/Copper electron.tif": [
            "Spectra/mixed/Copper electron.txt",
            "Spectra/mixed/a.txt",
        ],
    }
    assert rejected.value.post_data_json["sem_edx_associations"] == expected
    assert start.value.post_data_json["sem_edx_associations"] == expected
    expect(page.locator("#status")).to_contain_text("Import complete.", timeout=30000)
    job = core._load_job(site.dispatched[-1])
    assert job["sem_edx_associations"] == expected
    assert job["uploaded_bytes"] == sum(
        f.stat().st_size for f in folder.rglob("*") if f.is_file()
    )
    for entry in job["files"]:
        assert digest(
            root / "uploads" / job["job_id"] / entry["staged_path"]
        ) == digest(root / entry["relative_path"])
    assert not problems, problems
    page.close()


def main():
    """Inputs: Chromium and Django test tools. Output: complete browser transport checks."""
    with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        with serve(Path(work)) as url:
            exercise_preferences(browser, url)
            exercise_page(browser, Path(work), url)
            exercise_handoff(browser, url)
            exercise_spectrum_mapping(browser, Path(work), url)
            exercise_transport(browser, url)
        browser.close()
    print("Upload browser checks passed: replay, exact bytes, CSRF, LAN, cancellation")


if __name__ == "__main__":
    main()
