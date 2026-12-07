# Mascot

## GitHub hero (0.1.10)

`mascot-0.1.10.jpg` is the current README/GitHub hero: the MDTPDB duck meets
the PostgreSQL elephant. The previous `mascot-original.png` is intentionally
kept in this directory as the earlier mascot.


MDTPDB's mascot is a cheerful data-engineer duck with a stack of parquet-style
data blocks — a nod to DuckDB, parquet storage and analytical workloads.

- `mascot.png` — final image with the MDTPDB speech bubble.
- `mascot-clean.png` — same image without text.

Generated locally with Stable Diffusion 1.5 (Realistic Vision 5.1) for this
project. The prompt used:

> cheerful flat vector duck mascot sticker, database analyst, wearing an orange
> scarf and a tiny blue cap, hugging a stack of parquet file blocks, thick clean
> outlines, simple shapes, teal orange cream palette, isolated on plain white
> background, centered full body, playful modern tech mascot, no text

The speech bubble text was added afterwards with Pillow. If the project later
gets an official logo, this image can be replaced without affecting the code.


## Roast duck alternative

`mascot-roast-duck.png` is a second, more mischievous take: a whole roasted
duck character on a plate, Disney-cartoon style, with parsley and a bow tie.
Prompt:

> whimsical Disney style cartoon illustration of a whole roast duck on a
> serving plate, crispy golden brown skin, shiny glaze, a red apple in its
> beak, big cute eyes, smiling, parsley and vegetables around, soft warm
> background, no gore, no text

The model reliably rendered the roasted character but ignored the apple in the
beak; the clean character version was kept because the manual apple composite
looked like a clown nose. A later hand-made apple prop can be added if needed.


## Apple duck alternative

`mascot-apple-duck.png` is the closest the generator got to the requested
"roasted duck with an apple in its beak": a Disney-style duck with a crispy
brown wing and a shiny red apple held in its beak.

Prompt:

> side view Disney cartoon duck character eating a red apple, the apple is
> inside its open beak, golden brown roasted duck skin, crispy glaze, big
> friendly eye, cream background, full body, thick outlines, funny, no gore,
> no text

The body stayed pale rather than fully roasted, so this is a character
alternative rather than a literal roast.


## Simple mascot

`mascot-simple.png` is the simplified, logo-like version of the original
"duck boss controlling the flock" concept: a flat vector duck in a dark hoodie
and cyan visor, flanked by two small duck agents.

Prompt:

> minimal flat vector mascot logo, mysterious duck boss wearing a dark hoodie
> and glowing cyan visor, holding marionette strings attached to three tiny
> duck silhouettes, cyberpunk conspiracy, teal cyan and orange palette, dark
> navy background, simple geometric shapes, thick clean outlines, centered
> composition, no text, clean vector illustration

The model produced two visible agents instead of three, which keeps the mark
readable at small sizes. This is the preferred project mascot; the detailed
images remain as alternatives.


## Original concept

`mascot-original.png` is the duck-boss concept supplied by the project owner:
a hooded cyberpunk duck at a control table, connected by glowing strings to a
team of smaller duck agents. It was the README mascot before 0.1.10. The simplified
vector draft remains in `mascot-simple.png` for a later iteration.
