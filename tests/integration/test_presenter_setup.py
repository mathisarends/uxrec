import asyncio
import threading

import pytest

from uxrec.ui.server import make_server


@pytest.mark.integration
async def test_swapping_screens_in_setup_labels_the_live_preview(recording, tmp_path):
    server, url = make_server(tmp_path, None, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        await recording.recorder.navigate(recording.tab, url + "demo?setup=1")
        async with asyncio.timeout(10):
            while not await recording.evaluate(
                "document.querySelector('[name=record_display]')?.value"
            ):
                await asyncio.sleep(0.05)

        assert await recording.evaluate("""(() => {
            const form = document.getElementById("start-form");
            const before = [form.record_display.value, form.studio_display.value];
            form.record_display.value = "DISPLAY2";
            form.record_display.dispatchEvent(new Event("input", { bubbles: true }));
            return [...before, form.record_display.value, form.studio_display.value];
        })()""") == ["DISPLAY1", "DISPLAY2", "DISPLAY2", "DISPLAY1"]
        await recording.evaluate("""(() => {
            const form = document.getElementById("start-form");
            form.consent_ref.value = "test";
            for (const box of form.querySelectorAll("[name=consent]")) box.click();
            const language = document.getElementById("language");
            language.value = "en";
            language.dispatchEvent(new Event("change"));
        })()""")
        assert await recording.evaluate("""(() => {
            const form = document.getElementById("start-form");
            return [document.documentElement.lang, form.studio_display.value,
                    document.querySelector("#presenter-screens legend").textContent,
                    form.consent_ref.value, document.getElementById("start-button").disabled];
        })()""") == ["en", "DISPLAY1", "Display setup", "test", False]
        await recording.evaluate("""(() => {
            document.getElementById("start-button").click();
        })()""")
        async with asyncio.timeout(8):
            while not await recording.evaluate(
                'document.getElementById("record-screen-label").textContent === "Display 2"'
            ):
                await asyncio.sleep(0.05)
        assert not await recording.evaluate('document.getElementById("live").hidden')
        await recording.evaluate('location.hash = "archiv/local/demo-P07"')
        async with asyncio.timeout(8):
            while not await recording.evaluate('!!document.querySelector("#review-body video")'):
                await asyncio.sleep(0.05)
        assert await recording.evaluate("""(() => {
            const video = document.querySelector("#review-body video");
            const language = document.getElementById("language");
            language.value = "de";
            language.dispatchEvent(new Event("change"));
            return [document.documentElement.lang, video === document.querySelector("video"),
                    video.getAttribute("aria-label"), document.title];
        })()""") == ["de", True, "Zeitlicher Ablauf der Aufnahme", "Labrec · Durchsicht"]
        await recording.recorder.navigate(recording.tab, url + "demo?setup=1")
        async with asyncio.timeout(8):
            while not await recording.evaluate(
                'document.getElementById("record-screen-label")?.textContent === "Bildschirm 2"'
            ):
                await asyncio.sleep(0.05)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
