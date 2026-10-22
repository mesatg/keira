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
