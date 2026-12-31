"""Run with the test dependencies and Chromium, outside the unit-test OMERO stubs."""

from itertools import permutations
import json
import os
from pathlib import Path
import runpy
import sys
from urllib.parse import parse_qs, urlparse

import django
from django.conf import settings
from django.template.loader import render_to_string
from django.urls import path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "omeroweb_omp_plugin"
ORIGIN = "https://test.invalid"
PREFIX = "/lab/metadata/"
sys.path.insert(0, str(ROOT))
# The package initializer normally loads the OMERO gateway. Only the literal
# message and provider catalogs are needed to render these browser fixtures.
MESSAGES = runpy.run_path(str(PLUGIN / "strings/messages.py"))
PROVIDERS = runpy.run_path(str(PLUGIN / "services/ai_providers.py"))
urlpatterns = [
    path(
        PREFIX.lstrip("/") + suffix, lambda _: None, name="omeroweb_omp_plugin_" + name
    )
    for name, suffix in (
        ("help", "help/"),
        ("root_status", "root-status/"),
        ("index", ""),
    )
]


def render(page, **context):
    """Inputs: page and synthetic context. Output: rendered HTML with real plugin messages."""
    return render_to_string(
        f"omeroweb_omp_plugin/{page}.html",
        {
            "user_id": 321,
            "chunk_size": 5,
            "max_parsed_variables": 15,
            "max_variable_sets": 12,
            **context,
        },
    )


def exercise_reordered_fields(page):
    """Inputs: open review dialog. Output: exact field selection across 24 orders."""
    fields = {"Well": "C02", "Channel": "GFP", "Channel 2": "DAPI", "Time point": "08"}
    rows = [
        {
            "img_id": idx,
            "filename": f"image_{idx}.tif",
            "fields": list(order),
            "values": [fields[k] for k in order],
            "source_columns": list(range(len(order))),
        }
        for idx, order in enumerate(permutations(fields), 10)
    ]
    page.evaluate("rows => metadataReview.show(rows)", rows)
    panel = page.get_by_role("group", name="Shared fields", exact=True)
    assert panel.get_by_role("checkbox").count() == len(fields)
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    channel = panel.get_by_role("checkbox", name="Channel", exact=True)
    channel.uncheck()
    selected = page.evaluate("metadataReview.read()")
    for row, subset in zip(rows, selected, strict=True):
        indices = [i for i, label in enumerate(row["fields"]) if label != "Channel"]
        assert subset == {
            **row,
            "fields": [row["fields"][i] for i in indices],
            "values": [row["values"][i] for i in indices],
            "source_columns": indices,
        }
    channel.check()
    assert page.evaluate("metadataReview.read()") == rows


def exercise(chromium, width):
    """Check ID binding, editable exclusions, state restoration and single submission.

    Inputs: browser and width. Output: one confirmed submission for exactly one image.
    """
    page = chromium.new_page(viewport={"width": width, "height": 820})
    page.set_default_timeout(10000)
    errors = []
    jobs = []
    delayed = []
    calls = []
    regex_requests = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    projects = {
        "owned": [{"id": 11, "name": "Trial"}],
        "read_annotate": [],
        "read_only": [],
    }
    index = render(
        "index",
        projects=projects,
        error_message="",
        default_variable_names_json="[]",
        ai_max_fields=15,
        messages_json=json.dumps(MESSAGES["index_messages"]()),
        ai_provider_options_json=json.dumps(PROVIDERS["list_ai_provider_options"]()),
        project_list_url=PREFIX + "projects/",
    )
    rows = [
        {
            "img_id": image_id,
            "filename": "sample_003_cond_a,b_decomposition.ome.tif",
            "fields": ["Sample", "Condition"],
            "values": ["003", "a,b"],
            "review": [
                {"label": "Sample", "value": "003", "include": True},
                {"label": "Condition", "value": "a,b", "include": True},
                {"label": "", "value": "decomposition", "include": False},
            ],
        }
        for image_id in (1, 2)
    ]
    positions = []
    dataset_requests = []

    def respond(route):
        """No provider, OMERO server or data access, even if a link changes.

        Inputs: intercepted browser request. Output: local asset, template or test JSON.
        """
        request = route.request
        url = urlparse(request.url)
        assert url.hostname == "test.invalid"
        if url.path.startswith("/lab/static/"):
            asset = PLUGIN / "static" / url.path.removeprefix("/lab/static/")
            assert asset.resolve().is_relative_to(PLUGIN / "static")
            return route.fulfill(path=asset)
        if url.path == PREFIX + "ai-credentials/":
            return route.fulfill(json={"providers": ["groq", "gemini", "claude"]})
        if url.path == PREFIX + "ai-credentials/models/":
            provider = parse_qs(url.query)["provider"][0]
            calls.append(provider)
            if provider == "groq":
                delayed.append(route)
                return None
            if provider == "claude" and calls.count(provider) == 1:
                return route.fulfill(status=503, json={"error": "Provider unavailable"})
            return route.fulfill(
                json={
                    "models": [{"id": provider + "-fresh"}],
                    "default_model": provider + "-fresh",
                    "supports_models": True,
                }
            )
        if url.path == PREFIX:
            if request.method == "GET":
                return route.fulfill(body=index, content_type="text/html")
            if b"list_datasets" in request.post_data_buffer:
                dataset_requests.append(route)
                return None
            if b"ai_regex" in request.post_data_buffer:
                regex_requests.append(route)
                return None
            if b"column_numbers" in request.post_data_buffer:
                positions.append(request.post_data_buffer)
                return route.fulfill(
                    json={"rows": rows, "source": "layout", "limited": False}
                )
            return route.fulfill(json={"rows": rows, "source": "ai", "limited": False})
        if url.path == PREFIX + "preview/":
            return route.fulfill(body=preview, content_type="text/html")
        if url.path == PREFIX + "start_job/":
            jobs.append(request.post_data_json)
            return route.fulfill(json={"job_id": "job", "total": 1})
        if "progress" in url.path:
            return route.fulfill(
                json={"finished": True, "percent": 100, "last_log": "Complete"}
            )
        return route.fulfill(json={"providers": [], "sets": [], "is_root_user": False})

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX, wait_until="networkidle")
    assert not errors, errors
    page.evaluate("""() => {
        setProjectSelection('11', 'Trial');
        renderDatasetRows([{id:88, name:'Z', image_count:1}, {id:89, name:'A', image_count:1}]);
        setSeparatorMode('ai_regex');
        openAiModal();
    }""")
    page.wait_for_function("aiCredentialProviders.has('groq')")
    page.select_option("#ai_provider_select", "local")
    with page.expect_request(
        lambda r: r.method == "POST" and urlparse(r.url).path == PREFIX
    ):
        page.evaluate("() => { aiProcessBtn.click(); aiProcessBtn.click(); }")
    assert page.is_disabled("#ai_process_btn")
    page.select_option("#ai_provider_select", "gemini")
    page.wait_for_function("aiModelSelect.value === 'gemini-fresh'")
    assert len(regex_requests) == 1
    regex_requests[0].fulfill(json={"regex": "old result"})
    page.wait_for_load_state("networkidle")
    assert page.input_value("#ai_regex_output") == ""
    assert page.is_disabled("#ai_transfer_btn") and page.is_enabled("#ai_process_btn")
    page.evaluate("""() => {
        closeAiModal();
        setSeparatorMode('ai_parse');
        openAiParseModal();
    }""")
    provider = "#ai_parse_provider_select"
    catalog = "#ai_parse_model_select"
    with page.expect_request("**/ai-credentials/models/?provider=groq"):
        page.select_option(provider, "groq")
    pending = page.get_attribute(catalog, "data-requires-model")
    page.select_option(provider, "gemini")
    page.wait_for_function("aiParseModelSelect.value === 'gemini-fresh'")
    assert len(delayed) == 1
    delayed.pop().fulfill(
        json={
            "models": [{"id": "stale"}],
            "default_model": "stale",
            "supports_models": True,
        }
    )
    page.wait_for_function("!providerModelsRequest.has('groq')")
    assert (pending, page.input_value(catalog)) == ("pending", "gemini-fresh")
    page.select_option(provider, "claude")
    page.wait_for_function("aiParseModalStatus.textContent === 'Provider unavailable'")
    page.select_option(provider, "local")
    assert page.is_hidden(catalog)
    page.select_option(provider, "claude")
    page.wait_for_function("aiParseModelSelect.value === 'claude-fresh'")
    assert calls.count("claude") == 2
    page.select_option("#ai_parse_method", "columns")
    assert page.is_hidden(provider) and page.is_hidden(catalog)
    assert page.input_value("#ai_parse_columns") == "*"
    page.click("#ai_parse_process_btn")
    page.wait_for_selector(".metadata-review-row")
    assert len(positions) == 1 and b"\r\n*\r\n" in positions[0]
    page.fill("#ai_parse_columns", "1,-1")
    page.click("#ai_parse_process_btn")
    page.wait_for_selector(".metadata-review-row")
    assert len(positions) == 2 and b"1,-1" in positions[1]
    assert all(
        needle not in request
        for request in positions
        for needle in (b'"provider"', b'"model"', b'"custom_instructions"')
    )
    page.fill("#ai_parse_columns", "2")
    assert page.is_disabled("#ai_parse_transfer_btn")
    page.select_option("#ai_parse_method", "custom")
    assert page.is_visible("#ai_parse_custom_instructions")
    assert page.is_visible(provider)
    page.select_option("#ai_parse_method", "auto")
    assert page.is_hidden("#ai_parse_custom_instructions")
    page.select_option("#ai_parse_provider_select", "local")
    page.click("#ai_parse_process_btn")
    page.wait_for_selector(".metadata-review-row")
    assert page.locator(".metadata-review-row").count() == 2
    mixed = page.locator("#ai_parse_selection_notice")
    page.evaluate("""() => metadataReview.show([
        {img_id: 3, filename:'run_03_plate_P1.tif', values:['03','P1'], fields:['Run','Plate']},
        {img_id: 4, filename:'plate_P2_run_06.tif', values:['P2'], fields:['Plate'], review:[
            {label:'Plate',value:'P2',include:true},
            {label:'Run',value:'06',include:false}
        ]},
        {img_id: 5, filename:'plate_P3.tif', values:['P3'], fields:['Plate']}
    ])""")
    assert mixed.is_visible() and "Run (1 of 2)" in mixed.inner_text()
    assert "Plate" not in mixed.inner_text()
    shared = page.get_by_role("group", name="Shared fields", exact=True)
    run = shared.get_by_label("Run")
    assert run.count() == 1 and run.evaluate("el => el.indeterminate")
    # Image 5 has only a Plate. No other row may change if clearing it is blocked.
    assert shared.get_by_label("Plate").is_disabled()
    run.press("Space")
    assert run.is_checked() and not run.evaluate("el => el.indeterminate")
    local = page.locator(".metadata-review-columns").nth(1).get_by_label("Run")
    assert local.is_checked()
    local.uncheck()
    assert run.evaluate("el => el.indeterminate")
    local.check()
    assert mixed.is_hidden()
    assert page.evaluate("metadataReview.read()[1].values") == ["P2", "06"]
    page.locator(".metadata-review-fields button").first.click()
    assert "Run (1 of 2)" in mixed.inner_text()
    page.get_by_label("value 2 for image 4", exact=True).fill("corrected")
    run.uncheck()
    assert [r["values"] for r in page.evaluate("metadataReview.read()")] == [
        ["P1"],
        ["P2"],
        ["P3"],
    ]
    run.check()
    assert [r["values"] for r in page.evaluate("metadataReview.read()")] == [
        ["P1"],
        ["P2", "corrected"],
        ["P3"],
    ]
    exercise_reordered_fields(page)
    page.evaluate("""() => metadataReview.show([
        {img_id: 6, filename:'A01_005.tif', values:['A01','005']},
        {img_id: 7, filename:'A02_013.tif', values:['A02','013']}
    ])""")
    page.get_by_role("button", name="Remove value 1 for image 7").click()
    assert "Column 1 (1 of 2)" in mixed.inner_text()
    page.get_by_role("button", name="Add value for image 7").click()
    page.get_by_label("value 2 for image 7", exact=True).fill("treated")
    sparse = page.evaluate("metadataReview.read()")
    assert sparse[1]["values"] == ["013", "treated"]
    assert sparse[1]["source_columns"] == [1, None]
    page.evaluate("rows => metadataReview.show(rows)", sparse)
    assert page.evaluate("metadataReview.read()") == sparse
    assert page.locator(".metadata-review-columns").count() == 2
    assert shared.count() == 0  # Never group unnamed positions or added values.
    assert "Column 2: 013" in page.locator(".metadata-review-columns").last.inner_text()
    page.locator(".metadata-review-columns").first.get_by_label(
        "Column 1: A01"
    ).uncheck()
    assert page.evaluate("metadataReview.read()[0].source_columns") == [1]
    page.evaluate("rows => metadataReview.show(rows)", rows)
    assert mixed.is_hidden()

    optional = page.locator(".metadata-review-columns > label:last-of-type input")
    optional.check()
    assert page.evaluate("metadataReview.read().every(r => r.values.length === 3)")
    optional.uncheck()
    page.locator(".metadata-review-fields input").nth(3).fill("004")
    assert page.evaluate("metadataReview.read()[1].values[0]") == "004"
    assert page.evaluate("metadataReview.read()[0].values[1]") == "a,b"
    page.locator(".metadata-review-row > button").first.click()
    assert page.evaluate("metadataReview.read() === null")
    page.locator(".metadata-review-fields span:last-child button").first.click()
    assert page.evaluate("metadataReview.read()[0].values.length") == 2
    dialog = page.locator(".metadata-review-dialog")
    for control in (
        "#ai_parse_output",
        "#ai_parse_process_btn",
        "#ai_parse_transfer_btn",
    ):
        assert dialog.locator(control).is_visible(), control
    assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    page.click("#ai_parse_transfer_btn")
    values = json.loads(page.evaluate("aiParsedJsonInput.value"))
    assert values[1]["values"] == ["004", "a,b"]
    assert not page.evaluate(
        "JSON.parse(localStorage.getItem(STATE_STORAGE_KEY)).ai_parsed_json"
    )
    page.reload(wait_until="networkidle")
    assert page.evaluate(
        "aiParseTransferred && JSON.parse(aiParsedJsonInput.value)[1].values[0] === '004'"
    )
    page.evaluate("""() => {
        datasetSelectAll.checked = false;
        datasetSelectAll.dispatchEvent(new Event('change'));
        applyDatasetSort('id');
    }""")
    assert page.evaluate(
        "!getSelectedDatasetIds().length && !aiParseTransferred && !aiParsedJsonInput.value"
    )
    loader = page.locator("#dataset_selection_btn")
    with page.expect_request(
        lambda r: r.method == "POST" and urlparse(r.url).path == PREFIX
    ):
        page.evaluate("() => { datasetButton.click(); datasetButton.click(); }")
    assert loader.is_disabled() and len(dataset_requests) == 1
    refreshed = [
        {"id": 88, "name": "Z", "image_count": 1},
        {"id": 89, "name": "A", "image_count": 1},
        {"id": 90, "name": "New", "image_count": 2},
    ]
    dataset_requests.pop().fulfill(json={"datasets": refreshed})
    page.wait_for_function("!datasetButton.disabled && lastDatasetRows.length === 3")
    assert page.evaluate("getSelectedDatasetIds()") == []
    page.locator('[data-dataset-id="88"]').check()
    with page.expect_request(
        lambda r: r.method == "POST" and urlparse(r.url).path == PREFIX
    ):
        loader.click()
    dataset_requests.pop().fulfill(json={"datasets": refreshed[::2]})
    page.wait_for_function("!datasetButton.disabled && lastDatasetRows.length === 2")
    assert page.evaluate("getSelectedDatasetIds()") == ["88"]
    with page.expect_request(
        lambda r: r.method == "POST" and urlparse(r.url).path == PREFIX
    ):
        loader.click()
    page.evaluate(
        "() => { resetDatasetSelection(); setProjectSelection('11', 'Trial'); }"
    )
    assert loader.is_enabled()
    dataset_requests.pop().fulfill(json={"datasets": refreshed})
    page.wait_for_load_state("networkidle")
    assert page.evaluate("lastDatasetRows.length") == 0

    page.evaluate("""() => {
        collaborationToggle.checked = true;
        collaborationToggle.dispatchEvent(new Event('change'));
    }""")
    assert page.evaluate("!projectSelect.value")

    preview = render(
        "preview",
        project_label="Trial",
        project_id=11,
        separator_mode="ai_parse",
        raw_seps="",
        preview_count=2,
        reviewed_rows=values,
        reviewed_headings=["Sample", "Condition"],
        preview_rows=[
            dict(row, ds_label="Test", vars_display="test") for row in values
        ],
        saved_preferences={"jobBatchSize": 23, "maxVariableSets": 19},
        max_vars=2,
        var_range=range(1, 3),
        default_vars_json="[]",
        vars_limit_exceeded=False,
        max_vars_uncapped=2,
        messages_json=json.dumps(
            MESSAGES["build_message_payload"](MESSAGES["PREVIEW_MESSAGE_NAMES"])
        ),
    )
    page.goto(ORIGIN + PREFIX + "preview/", wait_until="networkidle")
    assert page.evaluate("CHUNK_SIZE_USER") == 23
    assert page.input_value("#var_name_1") == "Sample"
    page.locator('[data-image-id="1"]').uncheck()
    page.evaluate("() => { startSaveJob(); startSaveJob(); }")
    page.wait_for_function(
        "document.querySelector('#progress-bar').textContent.includes('100%')"
    )
    assert len(jobs) == 1
    assert jobs[0]["image_ids"] == [2]
    assert jobs[0]["reviewed_rows"] == [values[1]]
    assert not errors, errors
    page.close()


def exercise_preferences(browser):
    """Apply confirmed choices, reject malformed/failed responses and retain local drafts.

    Inputs: browser and review page. Output: confirmed preferences without losing unsaved edits.
    """
    page = browser.new_page()
    page.set_default_timeout(5000)
    issues, writes, pending = [], [], []
    page.on("pageerror", lambda exc: issues.append(str(exc)))
    initial = {
        "jobBatchSize": 19,
        "maxParsedVariables": 10,
        "maxVariableSets": 18,
        "defaultVariableNames": ["t", "z"],
        "aiDefaults": {"parse": {"defaultProvider": "local"}},
    }
    source = dict(initial)

    def respond(route):
        """Inputs: test origin request. Output: local settings or review page response."""
        req = route.request
        url = urlparse(req.url)
        assert url.hostname == "test.invalid"
        if url.path.startswith("/lab/static/"):
            asset = PLUGIN / "static" / url.path.removeprefix("/lab/static/")
            assert asset.resolve().is_relative_to(PLUGIN / "static")
            return route.fulfill(path=asset)
        if url.path == PREFIX:
            return route.fulfill(
                body=render(
                    "index",
                    projects={"owned": [], "read_only": [], "read_annotate": []},
                    error_message="",
                    default_variable_names_json='["A","B"]',
                    ai_max_fields=15,
                    messages_json=json.dumps(MESSAGES["index_messages"]()),
                    ai_provider_options_json=json.dumps(
                        PROVIDERS["list_ai_provider_options"]()
                    ),
                    project_list_url=PREFIX + "projects/",
                    saved_preferences=source,
                ),
                content_type="text/html",
            )
        if url.path == PREFIX + "user-settings/save/":
            assert req.method == "POST"
            writes.append(req.post_data_json["settings"])
            pending.append(route)
            return
        return route.fulfill(
            json={"providers": [], "is_root_user": False, "models": []}
        )

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX, wait_until="networkidle")
    page.evaluate("userSettingsBtn.click()")
    assert page.input_value("#user_setting_job_batch") == "19"
    assert page.is_checked("#ai_parse_default_toggle")
    for status, payload in [
        (503, {"error": "unavailable"}),
        (200, {"success": False}),
        (200, {}),
    ]:
        with page.expect_request("**/user-settings/save/"):
            page.evaluate("aiParseDefaultToggle.click()")
        page.wait_for_function("userSettingsOverlay.inert")
        assert writes[-1]["aiDefaults"]["parse"]["defaultProvider"] == ""
        assert page.evaluate("aiDefaultsState.parse.defaultProvider") == "local"
        pending.pop().fulfill(status=status, json=payload)
        page.wait_for_function("!userSettingsOverlay.inert")
        assert page.is_checked("#ai_parse_default_toggle")
        assert (
            page.evaluate(
                "JSON.parse(localStorage.getItem(userSettingsStorageKey)).aiDefaults.parse.defaultProvider"
            )
            == "local"
        )
        page.evaluate("hideNonBlockingModal()")

    page.fill("#user_setting_job_batch", "27")
    with page.expect_request("**/user-settings/save/"):
        page.evaluate("() => { userSettingsSave.click(); userSettingsSave.click(); }")
    page.wait_for_function("userSettingsOverlay.inert")
    assert len(pending) == 1 and len(writes) == 4
    pending.pop().fulfill(json={"success": True, "settings": writes[-1]})
    page.wait_for_function(
        "!userSettingsOverlay.inert && userSettingsOverlay.style.display === 'none'"
    )
    assert page.evaluate("loadUserSettings().jobBatchSize") == 27
    source = None
    page.reload(wait_until="networkidle")
    assert page.evaluate("loadUserSettings().jobBatchSize") == 27
    source = {}
    page.reload(wait_until="networkidle")
    assert page.evaluate("loadUserSettings()") is None
    page.add_init_script("""for (const name of ['localStorage','sessionStorage']) {
        Object.defineProperty(window, name, {get: () => { throw new Error('unavailable'); }});
    }""")
    source = initial
    page.reload(wait_until="networkidle")
    assert not issues, issues
    page.evaluate("() => { userSettingsBtn.click(); resetAllSelections(); }")
    assert page.evaluate("loadUserSettings().jobBatchSize") == 19
    assert not issues, issues
    page.close()


def main():
    """Inputs: local templates and Chromium. Output: desktop and narrow-layout checks."""
    settings.configure(
        SECRET_KEY=os.urandom(40),
        ALLOWED_HOSTS=["test.invalid"],
        ROOT_URLCONF=__name__,
        STATIC_URL="/lab/static/",
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [
                    path / "templates"
                    for path in (PLUGIN, ROOT / "omero_plugin_common")
                ],
            }
        ],
    )
    django.setup()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (1250, 390):
            exercise(browser, width)
            print(f"Metadata review passed at {width}px")
        exercise_preferences(browser)
        browser.close()


if __name__ == "__main__":
    main()
