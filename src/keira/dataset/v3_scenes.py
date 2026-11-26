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


# Candidates 73-96, added after the user saw too few gym and leggings photos in the first 72.
GYM_COUNT = 24

GYM_OUTFITS = [
    "a black sports bra and high-waisted black leggings",
    "a fitted white crop tank top and grey leggings",
    "a matching sage green sports bra and biker shorts set",
    "a cropped zip-up training jacket, a sports bra and black leggings",
    "a burgundy seamless sports bra and matching leggings",
    "an oversized grey crop sweatshirt over black leggings",
    "a white tennis skirt with a fitted sports crop top",
    "a navy one-shoulder sports top and navy leggings",
]

GYM_SETTINGS = [
    ("a modern gym with weight racks and a large wall mirror", "bright indoor light"),
    ("a pilates studio with reformer machines and big windows", "soft daylight"),
    ("an outdoor running path along the beach", "early morning sun"),
    ("a hiking trail above Los Angeles", "bright morning sun"),
    ("a yoga mat in her bright Koreatown studio apartment", "soft window light"),
    ("a gym locker room with a large mirror", "bright indoor light"),
    ("an outdoor tennis court", "late afternoon sun"),
    ("a rooftop with a city view at sunrise", "warm sunrise light"),
]

GYM_EXPRESSIONS = [
    "confident post-workout glow, steady gaze into the lens",
    "focused and determined, no smile, intense eyes",
    "playful grin, slightly out of breath",
    "smirk while catching her breath",
    "proud satisfied smile, chin up",
    "sultry look straight into the camera, lips relaxed",
    "laughing, eyes squinting",
    "calm and centered, soft closed-lip smile",
]

GYM_GESTURES = [
    "one hand on her hip, the other holding a water bottle",
    "tying her hair up into a high ponytail with both hands",
    "stretching one arm across her chest",
    "wiping her forehead with a small towel",
    "leaning on a weight rack with one arm",
    "sitting on a bench with her forearms on her knees",
    "standing tall with her hands on her hips",
    "walking toward the camera mid-stride",
    "adjusting the waistband of her leggings",
]

GYM_FRAMINGS = [
    "mirror selfie, full body",
    "full body, shot from a low angle so she looks tall",
    "selfie at arm's length, waist-up",
    "knee-up portrait",
    "three-quarter view, waist-up",
]


def gym_scenes() -> list[Scene]:
    scenes = []
    for i in range(GYM_COUNT):
        setting, light = GYM_SETTINGS[(i * 3) % len(GYM_SETTINGS)]
        scenes.append(
            Scene(
                framing=GYM_FRAMINGS[i % len(GYM_FRAMINGS)],
                expression=f"{GYM_EXPRESSIONS[(i * 5) % len(GYM_EXPRESSIONS)]}, {GYM_GESTURES[(i * 2) % len(GYM_GESTURES)]}",
                outfit=GYM_OUTFITS[(i * 7) % len(GYM_OUTFITS)],
                setting=setting,
                lighting=light,
                earrings=EARRINGS[(i * 2) % len(EARRINGS)],
            )
        )
    return scenes


def all_v3_scenes() -> list[Scene]:
    """Candidates 1-72: v3_scenes(), 73-96: gym_scenes(), 97-104: fitted_scenes()."""
    return v3_scenes() + gym_scenes() + fitted_scenes()


# Candidates 97-104: the first gym leggings looked two sizes too big and unreal; these fit like real leggings.
FITTED_COUNT = 8

FITTED_OUTFITS = [
    "a black sports bra and skin-tight high-waisted black leggings that fit her body snugly like real activewear",
    "a fitted white crop tank top and snug second-skin grey leggings",
    "a burgundy sports bra and matching skin-tight seamless leggings",
    "a navy sports top and snug-fitting navy leggings hugging her legs",
]


def fitted_scenes() -> list[Scene]:
    scenes = []
    for i in range(FITTED_COUNT):
        setting, light = GYM_SETTINGS[(i * 3 + 1) % len(GYM_SETTINGS)]
        scenes.append(
            Scene(
                framing=GYM_FRAMINGS[(i * 2) % len(GYM_FRAMINGS)],
                expression=f"{GYM_EXPRESSIONS[(i * 3) % len(GYM_EXPRESSIONS)]}, {GYM_GESTURES[(i * 4) % len(GYM_GESTURES)]}",
                outfit=FITTED_OUTFITS[i % len(FITTED_OUTFITS)],
                setting=setting,
                lighting=light,
                earrings=EARRINGS[i % len(EARRINGS)],
            )
        )
    return scenes
