from keira.character import Scene

# Candidates 49-78: expression and body-language variety for retraining the
# LoRA, which learned a near-constant smile from the first training set.
EXPRESSION_SCENES = [
    ("close-up portrait", "soft morning window light", "a cozy studio apartment bed with rumpled white sheets", "an oversized grey hoodie", "just woke up, sleepy half-closed eyes, no smile, one hand rubbing her eye", "thin silver hoop earrings"),
    ("head and shoulders", "warm indoor lamp light", "a small apartment kitchen at night", "a baggy cream knit sweater", "bored and deadpan, flat mouth, chin resting on her hand", "small gold stud earrings"),
    ("waist-up", "soft overcast daylight", "a laundromat with rows of washing machines", "a navy crewneck sweatshirt", "fed up, eyes rolled upward, lips pressed together, arms crossed", "pearl stud earrings"),
    ("close-up portrait", "golden hour", "a sidewalk with palm trees behind her", "an oversized beige cardigan", "laughing hard with her mouth wide open, eyes squeezed shut, hand over her chest", "thin silver hoop earrings"),
    ("head and shoulders", "warm cafe light", "a cozy coffee shop corner with plants", "a chunky oatmeal knit sweater", "calm and quietly confident, slight closed-mouth look, both hands around a ceramic mug", "tiny gold huggie hoop earrings"),
    ("waist-up", "bright midday sun", "a park with green grass and trees", "a plain white t-shirt under an open flannel shirt", "squinting into the sun, nose scrunched, hand shading her eyes", "small gold stud earrings"),
    ("close-up portrait", "soft window light", "a bedroom with a reading lamp", "a soft lavender hoodie", "tired after a long day, heavy eyelids, no smile, head leaning on her hand", "thin silver hoop earrings"),
    ("head and shoulders", "evening city lights", "a car passenger seat at night", "a black puffer jacket", "singing along with her mouth open, eyes closed, one hand raised", "small silver drop earrings"),
    ("waist-up", "soft overcast daylight", "a farmers market with fruit stalls", "a cozy knit cardigan over a white tee", "surprised, eyebrows raised, mouth slightly open, holding up a peach", "pearl stud earrings"),
    ("close-up portrait", "golden hour", "a rooftop at sunset", "an oversized denim jacket", "alluring soft gaze straight into the camera, lips relaxed, no smile, fingers tucking hair behind her ear", "thin silver hoop earrings"),
    ("head and shoulders", "warm indoor lamp light", "a desk with a laptop and notebooks", "a grey zip-up hoodie", "focused and serious, slightly furrowed brows, pen held to her lips", "tiny gold huggie hoop earrings"),
    ("waist-up", "gym fluorescent light", "a gym with weights and mats", "a black sports top under an open zip hoodie, leggings", "out of breath and sweaty, cheeks flushed, mouth open, hand on her hip", "small gold stud earrings"),
    ("close-up portrait", "soft morning light", "a kitchen counter with a breakfast plate", "a baggy striped long-sleeve tee", "mid-bite of toast, cheeks full, eyes amused", "thin silver hoop earrings"),
    ("head and shoulders", "soft overcast daylight", "a bus stop on a city street", "an oversized cream turtleneck sweater", "annoyed and impatient, frowning, checking the time with her arm raised", "small silver drop earrings"),
    ("waist-up", "warm golden hour", "a beach boardwalk", "an oversized sage green sweatshirt", "giggling shyly, looking down and away, hand covering her mouth", "pearl stud earrings"),
    ("close-up portrait", "soft window light", "a cozy living room couch with blankets", "a chunky knit blanket wrapped around her shoulders", "content and peaceful, eyes half closed, soft relaxed mouth", "thin silver hoop earrings"),
    ("head and shoulders", "warm indoor light", "a vintage clothing shop with racks", "a brown corduroy jacket over a cream sweater", "skeptical, one eyebrow raised, lips pursed, holding a hanger", "tiny gold huggie hoop earrings"),
    ("waist-up", "evening warm lamp light", "a small apartment with fairy lights", "an oversized black hoodie", "crying with laughter, mouth open, wiping a tear with one finger", "small gold stud earrings"),
    ("close-up portrait", "bright midday sun", "a sunny street corner", "a white oversized button-down over a tank top", "pouting playfully, cheeks puffed, eyes looking up", "pearl stud earrings"),
    ("head and shoulders", "soft overcast daylight", "a train platform", "a long camel coat over a grey hoodie", "lost in thought, gazing off to the side, no smile, hands in coat pockets", "thin silver hoop earrings"),
    ("waist-up", "warm indoor lamp light", "a sewing desk with fabric and thread", "an oversized cream cardigan", "concentrating hard, tongue slightly out, threading a needle", "small silver drop earrings"),
    ("close-up portrait", "golden hour", "a hillside trail with dry grass", "a cozy fleece pullover", "wind in her hair, squinting and laughing, hand pushing hair from her face", "tiny gold huggie hoop earrings"),
    ("head and shoulders", "soft morning window light", "a bathroom mirror area with plants", "a fluffy white bathrobe over pajamas", "half-asleep yawn, mouth open, eyes shut", "small gold stud earrings"),
    ("waist-up", "warm cafe light", "a bakery counter with pastries", "an oversized grey knit sweater", "excited, eyes wide, both hands pressed together under her chin", "pearl stud earrings"),
    ("close-up portrait", "evening city lights", "a city street at night with blurred lights", "a black leather jacket over a hoodie", "cool and unbothered, neutral expression, looking slightly past the camera", "thin silver hoop earrings"),
    ("head and shoulders", "soft overcast daylight", "a grocery store aisle", "a navy zip-up sweatshirt", "confused, tilting her head, holding two items and comparing them", "small silver drop earrings"),
    ("waist-up", "warm indoor lamp light", "a kitchen with a pot on the stove", "a baggy t-shirt and an apron", "tasting from a wooden spoon, eyes widened, lips rounded in surprise", "tiny gold huggie hoop earrings"),
    ("close-up portrait", "soft window light", "a bed with a laptop and blankets", "a cozy oversized sweatshirt", "sad and pouty, lower lip out, eyes looking down at the screen", "small gold stud earrings"),
    ("head and shoulders", "golden hour", "a balcony with potted plants", "a soft knit cardigan", "smug little grin, one corner of her mouth up, arms folded", "pearl stud earrings"),
    ("waist-up", "bright midday sun", "a quiet residential sidewalk with trees", "a chunky cream sweater and jeans", "caught mid-laugh while walking, looking back over her shoulder", "thin silver hoop earrings"),
]


def expression_scenes() -> list[Scene]:
    return [
        Scene(framing=f, lighting=l, setting=s, outfit=o, expression=e, earrings=r)
        for f, l, s, o, e, r in EXPRESSION_SCENES
    ]
