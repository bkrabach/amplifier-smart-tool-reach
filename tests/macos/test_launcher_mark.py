"""The launcher's menu-bar item: its mark, drawn by the launcher's own code."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "platforms/macos/AmplifierReachLauncher.swift"

# Draws both marks the way a menu bar does (the shape alone, at two pixels to the point) and reports what came out.
HARNESS = r"""
func bitmap(_ pixels: Int) -> NSBitmapImageRep {
    NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4,
                     hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
}
func drawn(_ image: NSImage, over background: NSColor?) -> NSBitmapImageRep {
    let rep = bitmap(36)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    if let background { background.set(); NSRect(x: 0, y: 0, width: 36, height: 36).fill() }
    image.draw(in: NSRect(x: 0, y: 0, width: 36, height: 36))
    NSGraphicsContext.restoreGraphicsState()
    return rep
}
func alpha(_ rep: NSBitmapImageRep, _ x: Int, _ y: Int) -> Double { Double(rep.colorAt(x: x, y: y)?.alphaComponent ?? 0) }
func facts(_ working: Bool) -> [String: Any] {
    let image = AmplifierReachLauncher.mark(working: working), rep = drawn(image, over: nil)
    var covered = 0, rows: [String] = []
    for y in 0..<36 {
        var row = ""
        for x in 0..<36 { let on = alpha(rep, x, y) > 0.5; covered += on ? 1 : 0; row += on ? "#" : "." }
        rows.append(row)
    }
    let over = drawn(image, over: .green)
    var lowest = 1.0
    for y in 0..<36 { for x in 0..<36 { lowest = min(lowest, alpha(over, x, y)) } }
    return ["template": image.isTemplate, "width": image.size.width, "height": image.size.height, "covered": covered,
            "rows": rows, "lowest_alpha_over_a_background": lowest]
}
let report: [String: Any] = ["idle": facts(false), "working": facts(true)]
print(String(data: try! JSONSerialization.data(withJSONObject: report), encoding: .utf8)!)
"""


def mark_source():
    """The launcher's `mark(working:)`, from its first line to the brace that closes it."""
    lines = SOURCE.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("    static func mark(working:Bool) -> NSImage {"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "    }")
    return "\n".join(lines[start : end + 1])


def test_the_menu_bar_item_gets_an_image_and_never_a_title():
    source = SOURCE.read_text()
    assert "button.image = AmplifierReachLauncher.mark(working:" in source
    assert "squareLength" in source
    assert "button.title" not in source and "button?.title" not in source
    # The name stays reachable without the text: in the tooltip and in what VoiceOver reads.
    assert 'button.toolTip = "Amplifier Reach' in source
    assert 'button.setAccessibilityLabel("Amplifier Reach' in source


@pytest.mark.skipif(sys.platform != "darwin", reason="Draws with AppKit")
def test_the_mark_is_a_template_image_whose_two_states_differ_in_shape(tmp_path):
    program = tmp_path / "main.swift"
    program.write_text("import Cocoa\nenum AmplifierReachLauncher {\n" + mark_source() + "\n}\n" + HARNESS)
    binary = tmp_path / "mark"
    subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", str(program), "-o", str(binary)], check=True, timeout=300)
    report = json.loads(subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=60).stdout)
    idle, working = report["idle"], report["working"]
    for state in (idle, working):
        # A template image takes the menu bar's colour; 18 points is the size of a menu-bar glyph.
        assert state["template"] is True
        assert (state["width"], state["height"]) == (18, 18)
        # Nothing touches the image's edge, so the menu bar's own spacing stays around it.
        assert set(state["rows"][0]) == set(state["rows"][-1]) == {"."}
        assert all(row[0] == row[-1] == "." for row in state["rows"])
    # Idle is a letter made of strokes; at work it is a filled square with the letter cut out of it.
    assert 150 < idle["covered"] < 400
    assert idle["covered"] * 2 < working["covered"]
    square = 32 * 32
    assert square * 0.7 < working["covered"] < square * 0.9
    centre = [row[10:26] for row in working["rows"][10:26]]
    assert any("." in row for row in centre)
    assert idle["rows"] != working["rows"]
    # The cut-out is made inside the image: drawn over a background it leaves that background whole.
    assert idle["lowest_alpha_over_a_background"] == 1.0
    assert working["lowest_alpha_over_a_background"] == 1.0
