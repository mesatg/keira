"""LoRA v3 training candidates (2026-11-26).

The user wants Kei to stay the same person across expressions, mimics, hand and arm movements and poses,
with a focus on attractive, confident, assertive looks and poses, and varied, bold, mostly sunny-weather
outfits (shorts, leggings, crop tops). Her beauty mark is gone: the generator asks for clear skin.

The lists are rotated with steps that share no factor with their lengths (lighting comes with the place), so every expression, gesture,
framing, outfit, setting and light appears several times in different combinations.
"""

from keira.character import Scene

V3_COUNT = 72

EXPRESSIONS = [
    "sultry confident gaze straight into the lens, lips softly parted, chin slightly down",
    "fierce assertive stare into the camera, no smile, strong steady eyes",
    "smirk with one corner of her mouth raised, eyes locked on the lens",
    "alluring half-smile while looking back at the camera",
    "playful wink with a confident grin",
    "flirty look, lightly biting her lower lip",
    "head tilted with a knowing smile, eyes slightly narrowed",
    "cool and unbothered, neutral mouth, looking just past the camera",
    "big bright laugh with her head thrown back, eyes squeezed shut",
    "blowing a kiss toward the camera",
    "surprised, eyebrows raised, mouth open in an O",
    "playful pout with pushed-out lips",
    "serious and focused, intense eyes, no smile",
    "soft dreamy look, eyes half closed, relaxed lips",
    "teasing, tongue poking out, eyes laughing",
    "unimpressed eye roll, lips pressed together",
    "shy giggle, looking down and away",
    "squinting in the sun, nose scrunched, wide grin",
    "proud satisfied grin, chin up",
    "mid-sentence, talking to someone off-camera, animated face",
]

GESTURES = [
    "one hand on her hip, weight on one leg",
    "running her fingers through her hair",
    "caught mid hair flip, hair swinging",
    "walking toward the camera mid-stride",
    "leaning back against a wall with one knee bent",
    "sitting on steps with her elbows on her knees",
    "both arms raised in a lazy stretch",
    "pushing her sunglasses up onto her head",
    "both hands lightly framing her face",
    "making a peace sign next to her face",
    "pointing straight at the camera",
    "holding an iced coffee up toward the camera",
    "turning to look over her shoulder",
    "dancing with both arms up, mid-move",
    "arms crossed confidently",
    "tucking her hair behind one ear",
    "resting her chin on her hand",
]

FRAMINGS = [
    "selfie at arm's length, close-up of her face and shoulders",
    "mirror selfie, full body",
    "close-up portrait, front view",
    "head and shoulders, three-quarter view of her face",
    "waist-up",
    "full body, shot from a low angle so she looks tall",
    "profile view, head and shoulders",
    "shot from slightly above, she looks up at the camera",
    "knee-up portrait",
    "over-the-shoulder shot from behind, her face turned back to the camera",
    "selfie at arm's length, slightly high angle, waist-up",
]

OUTFITS = [
    "a white ribbed crop top and high-waisted denim shorts",
    "a black sports bra, an open oversized white shirt and black leggings",
    "a fitted black halter top and low-rise light-wash jeans",
    "a red bodycon mini dress",
    "a white tennis skirt and a cropped polo",
    "a lilac two-piece knit set: crop top and mini skirt",
    "a tight grey tank top and black biker shorts",
    "a satin slip dress in champagne",
    "a black tube top and khaki cargo pants",
    "a leather mini skirt and a fitted black crop tee",
    "a cropped denim jacket over a bralette-style crop top and a denim mini skirt",
    "a sporty zip-up crop jacket and matching leggings",
    "a linen button-up tied at the waist over a bandeau top, with linen shorts",
]

# Each place comes with a light that fits it, so no scene asks for midday sun on a night street.
SETTINGS = [
    ("a sunny beach boardwalk in Venice with palm trees", "bright midday sun"),
    ("a rooftop pool deck overlooking Los Angeles", "warm golden hour"),
    ("a palm-lined street in West Hollywood", "late afternoon sun"),
    ("the Santa Monica pier with the ocean behind her", "warm golden hour"),
    ("a dusty hiking trail above Los Angeles", "bright morning sun"),
    ("the front seat of a convertible with the top down", "bright midday sun"),
    ("a cafe terrace with umbrellas and plants", "soft daylight"),
    ("her bright Koreatown studio apartment", "soft window light"),
    ("a bathroom with a large mirror and plants", "soft window light"),
    ("a gym with weights and mirrors", "bright indoor light"),
    ("a city street at night with neon signs", "night neon light"),
    ("a house party living room with string lights", "phone flash at night"),
    ("a parking garage rooftop at sunset", "pink sunset light"),
]

EARRINGS = [
    "thin silver hoop earrings",
    "big gold hoop earrings",
    "small gold stud earrings",
    "small silver drop earrings",
    "tiny gold huggie hoop earrings",
]


def v3_scenes() -> list[Scene]:
    scenes = []
    for i in range(V3_COUNT):
        expression = EXPRESSIONS[i % len(EXPRESSIONS)]
        gesture = GESTURES[(i * 3) % len(GESTURES)]
        scenes.append(
            Scene(
                framing=FRAMINGS[(i * 4) % len(FRAMINGS)],
                expression=f"{expression}, {gesture}",
                outfit=OUTFITS[(i * 5) % len(OUTFITS)],
                setting=SETTINGS[(i * 7) % len(SETTINGS)][0],
                lighting=SETTINGS[(i * 7) % len(SETTINGS)][1],
                earrings=EARRINGS[(i * 3) % len(EARRINGS)],
            )
        )
    return scenes
