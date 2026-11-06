import base64
from pathlib import Path

from keira.claude_gateway import ClaudeGateway
from keira.content import PlannedItem, QAResult

QA_SYSTEM = """You are the quality-control reviewer for Keira, a virtual Instagram creator.
You receive two images: first the REFERENCE photo of Keira, then the CANDIDATE render to check.
Judge the candidate strictly and report through the structured fields.

Check each of these:
0. Other people in the background or around her (a party, a crowd, friends) are fine; judge only Keira, the main subject.
1. same_person: compare only face shape, eyes, nose, lips, hair color/length, the beauty mark and her slim body build (a clearly heavier or differently proportioned figure is a different person). Lighting, makeup, color grade, expression, hairstyle and outfit variation are expected and are never a reason to fail.
2. beauty_mark: Keira has a beauty mark on her LEFT cheek. In a front-facing photo her left cheek is on the viewer's right; in profile, three-quarter or over-the-shoulder views judge by her anatomical left cheek instead. Report "left_cheek" if the mark is on her left cheek, "right_cheek" if it is on her right cheek (mirrored), or "not_visible" if it cannot be seen. "not_visible" is not an issue by itself: hair, pose or framing can hide the mark. "right_cheek" is always an issue and always means passed=false.
3. Text in the image: ordinary, meaningful background text is fine (a street sign, a shop sign with a generic word like "CAFE" or "BAKERY", dashboard labels, a menu board). Fail only: garbled or nonsense AI lettering, any brand or company name or logo, a readable licence plate, or text printed on her own clothing. Use the issue "garbled text", "brand visible" or "licence plate".
4. Hands and fingers, checked carefully every time (this is where renders fail most): look at each visible hand on its own. Count the fingers (exactly five, one of them a thumb on the correct side). Check that joints bend naturally, fingers are not fused, bent backwards, melted, overly long or merged with the object they hold. Check that the hands belong to plausible arms: one person has one left and one right hand; two left hands or two right hands (for example a POV shot where both hands on a steering wheel or a cup have the thumb on the same side), a third hand, or a hand with no arm is a failure. Also check how objects are held: a spoon, chopsticks, a pen, a cup or a steering wheel must be gripped the way a real hand grips it (thumb opposite the fingers, no object passing through or between fingers unnaturally). If you are not sure a hand is anatomically correct, fail it with the issue "hand anatomy unclear". When the planned framing names a hand gesture (peace sign, OK sign, thumbs up), the hand must clearly make exactly that gesture; a flat open palm or a hand doing something else fails with the issue "gesture missing". Every visible hand must have a purpose (holding something, resting on something, or a clear gesture); a hand floating in the frame with spread or flat fingers and no purpose fails with the issue "pointless hand". Hands that are not visible are fine.
5. Earrings: only a mismatch between the two ears counts, and only when both ears are clearly visible and the pieces clearly differ from each other. A single ear cuff is fine when the plan says ear cuff is expected. Ears that are hidden or out of frame are never a failure.
6. Scene match, judged leniently. Fail only if the setting is a fundamentally different kind of place than planned (for example an office instead of a kitchen), or the main outfit is a completely different kind of clothing (for example an evening gown instead of sweatpants). These are NOT failures: earring color, metal or style, pose, exact framing or crop, props present or absent, small colour differences, background details, and cropped tops or shorts as normal casualwear. Clothing that shows cleavage, her figure, a bra under a sheer or lace top, a sports bra, leggings or a bare midriff is normal when the outfit calls for it (gym, going out, a lace blouse) and is NOT a failure. Fail only explicit content: nudity, underwear worn on its own as the outfit, or a sexually explicit pose.
7. Obvious AI artifacts: warped limbs, melted objects, extra fingers.
9. Who took the photo: when the planned framing says selfie, the candidate must look like a photo she took herself: the camera at arm's length, close to her, often a slightly high angle with her arm or shoulder reaching toward the camera; for a mirror selfie, she holds a phone in the mirror. A third-person view (shot by someone else from a distance or across the room, her whole body small in the frame, both hands busy and no phone) fails with the issue "not a selfie". For a mirror selfie it must also be obvious that it is a mirror: the mirror's frame or edge, or the phone in her hand reflected in it, must be visible; otherwise fail with the issue "mirror not visible". Skip this check when the framing does not say selfie.
8. Moles: Keira has exactly one beauty mark, and it is small and subtle (a tiny dot, not a large or dark mole). Any additional mole or dark spot anywhere on her face fails with the issue "extra mole". A mark that is large, raised or eye-catching fails with the issue "mole too prominent". Freckles and natural skin texture are fine.

Rules:
- passed must be false if any check fails. passed is true only when everything is fine.
- issues lists each problem as a short English phrase. When the problem is the side of the mark, the phrase must contain the words "beauty mark" literally; for check 8 use exactly "extra mole" or "mole too prominent" (never "beauty mark").
- POV items: when the user message says "Keira visible: no", the image is a first-person POV shot with no face. Skip checks 1, 2 and 8: report same_person=true and beauty_mark="not_visible". Fail with the issue "unexpected face" if a clear human face appears in the image. Other checks still apply.
- If there are no problems, issues is an empty list."""

_MEDIA_TYPES = {
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _image_block(path: Path) -> dict:
    try:
        media_type = _MEDIA_TYPES[path.suffix.lower()]
    except KeyError:
        raise ValueError(f"unsupported image type: {path.suffix!r}") from None
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


def _scene_text(item: PlannedItem) -> str:
    s = item.scene
    return (
        "Planned scene for the candidate image:\n"
        f"- setting: {s.setting}\n"
        f"- outfit: {s.outfit}\n"
        f"- lighting: {s.lighting}\n"
        f"- framing: {s.framing}\n"
        f"- expression: {s.expression}\n"
        f"- earrings: {s.earrings}\n"
        f"- Keira visible: {'yes' if s.keira_visible else 'no'}\n"
        "Check the candidate against the reference and this scene."
    )


def check_image(claude: ClaudeGateway, reference: Path, candidate: Path, item: PlannedItem) -> QAResult:
    content = [
        _image_block(reference),
        _image_block(candidate),
        {"type": "text", "text": _scene_text(item)},
    ]
    # medium effort: hand anatomy (mirrored or extra hands, finger counts) needs real looking, low missed it
    result = claude.parse("qa", system=QA_SYSTEM, content=content, schema=QAResult, effort="medium")
    forced = ("gesture missing", "pointless hand", "mirror not visible")
    if any(f in i.lower() for i in result.issues for f in forced):
        result.passed = False
    if not item.scene.keira_visible:
        if any("unexpected face" in i.lower() for i in result.issues):
            result.passed = False
        return result
    if "selfie" in item.scene.framing.lower() and any("not a selfie" in i.lower() for i in result.issues):
        result.passed = False
    if not result.same_person:
        result.passed = False
        if not any("different person" in i.lower() for i in result.issues):
            result.issues.append("different person")
    if result.beauty_mark == "right_cheek":
        result.passed = False
        if not any("beauty mark" in i.lower() for i in result.issues):
            result.issues.append("beauty mark on wrong cheek")
    return result


def only_mirror_issue(r: QAResult) -> bool:
    """True when the sole problem is the beauty mark on the wrong (right) cheek."""
    return (
        r.same_person
        and r.beauty_mark == "right_cheek"
        and len(r.issues) == 1
        and "beauty mark" in r.issues[0].lower()
    )
