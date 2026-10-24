from keira.character import Scene

FRAMINGS = [
    "close-up portrait",
    "head and shoulders",
    "waist-up",
    "three-quarter body",
    "full body",
    "over-the-shoulder glance",
]
LIGHTINGS = [
    "golden hour",
    "soft overcast daylight",
    "bright midday sun",
    "warm indoor lamp light",
    "neon evening city light",
    "window light",
]
SETTINGS = [
    "a sunny sidewalk in Silver Lake, Los Angeles",
    "a rooftop terrace overlooking downtown Los Angeles",
    "a leafy street in Venice Beach with colorful murals",
    "a minimalist coffee shop with plants and wood tables",
    "a boutique clothing store with racks of vintage jackets",
    "a palm-lined boulevard in West Hollywood",
    "a bright loft apartment with large windows",
]
OUTFITS = [
    "an oversized beige blazer over a white tee and straight jeans",
    "a black slip dress with a cropped denim jacket",
    "a cream knit sweater and pleated midi skirt",
    "a tailored linen shirt and wide-leg trousers",
    "a vintage band tee tucked into high-waisted denim shorts",
    "a long camel trench coat over a fitted turtleneck and jeans",
    "a floral sundress with white sneakers",
]
EXPRESSIONS = [
    "soft natural smile",
    "calm relaxed expression",
    "playful laugh",
    "thoughtful gaze off-camera",
    "confident look at the camera",
    "gentle closed-lip smile",
    "candid mid-conversation expression",
]
EARRINGS = [
    "thin silver hoop earrings",
    "small gold stud earrings",
    "pearl stud earrings",
    "small silver drop earrings",
    "a silver ear cuff",
    "tiny gold huggie hoop earrings",
]


def dataset_scenes() -> list[Scene]:
    scenes: list[Scene] = []
    for fi, framing in enumerate(FRAMINGS):
        for li, lighting in enumerate(LIGHTINGS):
            i = fi * len(LIGHTINGS) + li
            scenes.append(
                Scene(
                    setting=SETTINGS[i % len(SETTINGS)],
                    outfit=OUTFITS[(i * 3 + 1) % len(OUTFITS)],
                    lighting=lighting,
                    framing=framing,
                    expression=EXPRESSIONS[(i * 2 + 1) % len(EXPRESSIONS)],
                    earrings=EARRINGS[(i * 5 + 2) % len(EARRINGS)],
                )
            )
    return scenes


# Second batch: settings without walls or shop fronts that invite signage, and
# outfits without prints, so Kontext has no text to copy or invent.
EXTRA_SCENES = [
    ("close-up portrait", "golden hour", "a quiet beach in Santa Monica with soft waves", "a plain white linen shirt", "soft natural smile", "thin silver hoop earrings"),
    ("head and shoulders", "soft overcast daylight", "a grassy hill in Griffith Park with trees behind her", "a plain grey crewneck sweatshirt", "calm relaxed expression", "small gold stud earrings"),
    ("waist-up", "window light", "a cozy studio apartment with a bed and plants", "an oversized plain cream cardigan", "gentle closed-lip smile", "pearl stud earrings"),
    ("close-up portrait", "warm indoor lamp light", "a dim living room with a reading lamp", "a plain black turtleneck", "thoughtful gaze off-camera", "tiny gold huggie hoop earrings"),
    ("head and shoulders", "bright midday sun", "an open field of dry golden grass", "a plain sage green tank top", "playful laugh", "small silver drop earrings"),
    ("waist-up", "golden hour", "a pier railing with the ocean behind her", "a navy cable-knit sweater", "confident look at the camera", "a silver ear cuff"),
    ("three-quarter body", "soft overcast daylight", "a botanical garden path with tall green plants", "a plain light blue button-down shirt and white trousers", "candid mid-conversation expression", "thin silver hoop earrings"),
    ("close-up portrait", "soft overcast daylight", "a plain light grey studio backdrop", "a plain white t-shirt", "calm relaxed expression", "small gold stud earrings"),
    ("head and shoulders", "window light", "a kitchen with white cabinets and morning light", "a plain oatmeal knit sweater", "soft natural smile", "pearl stud earrings"),
    ("over-the-shoulder glance", "golden hour", "a sandy beach path with dune grass", "a plain olive utility jacket", "gentle closed-lip smile", "tiny gold huggie hoop earrings"),
    ("waist-up", "neon evening city light", "a car passenger seat at night with blurred city lights outside", "a plain black leather jacket over a white top", "thoughtful gaze off-camera", "small silver drop earrings"),
    ("three-quarter body", "warm indoor lamp light", "a bedroom with a linen-covered bed and soft lamps", "plain grey lounge pants and a white knit top", "playful laugh", "a silver ear cuff"),
]


def extra_scenes() -> list[Scene]:
    return [
        Scene(framing=f, lighting=l, setting=s, outfit=o, expression=e, earrings=r)
        for f, l, s, o, e, r in EXTRA_SCENES
    ]


def all_scenes() -> list[Scene]:
    """Candidates 1-36: dataset_scenes(), 37-48: extra_scenes(), 49-78: expression_scenes()."""
    from keira.dataset.expression_scenes import expression_scenes

    return dataset_scenes() + extra_scenes() + expression_scenes()
