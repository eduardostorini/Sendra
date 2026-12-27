"""Starter designs use the same editable blocks as saved messages."""

THEME = dict(background="#eef0f4", paper="#ffffff", ink="#20242c", accent="#ea580c",
             font="Arial", width=600, padding=32)
BLOCKS = {
    "brand": dict(text="Your brand", color="#191f2e", size=20, align="left", space=20),
    "hero": dict(label="NEW RELEASE", text="A fresh start", body="Meet our latest collection.",
                 color="#ffffff", background="#1c3355", size=40, align="left", space=38),
    "heading": dict(text="Section title", size=26, align="left", space=12),
    "text": dict(text="Write your message here.", size=16, align="left", space=10),
    "button": dict(text="Learn more", url="https://example.com", align="left", radius=8, space=16),
    "image": dict(url="", alt="Image description", link="", width=100, align="center", space=10),
    "columns": dict(left_title="First feature", left="Describe your first feature.",
                    right_title="Second feature", right="Describe your second feature.", space=16),
    "quote": dict(text="A few words from our community.", author="Customer name", space=18),
    "divider": dict(color="#e3e6eb", height=1, space=16),
    "spacer": dict(height=28),
    "footer": dict(text="Your company · City, Country", label="Unsubscribe", url="", align="center", space=22),
}


def block(kind, **values):
    return {"kind": kind, **BLOCKS[kind], **values}


def template(name, subject, preheader, blocks, **style):
    return dict(internal_name=name, subject=subject, preheader=preheader,
                design=dict(theme={**THEME, **style}, blocks=blocks))


TEMPLATES = {
    "welcome": template("Welcome email", "Welcome aboard, {firstname|friend}!", "A short guide to getting started.",
        [block("brand", text="orbit.", align="center", color="#4338ca", size=26),
         block("hero", label="WELCOME TO ORBIT", text="Good things\nstart here.", body="Your space is ready to explore.",
               color="#292060", background="#e8e5ff", align="center", size=48),
         block("text", text="Hi {firstname|friend},\n\nThanks for joining us! Start by setting up your profile and inviting a teammate. We're here if you need a hand.", space=24),
         block("button", text="Get started →", align="center", radius=28),
         block("divider"), block("footer", text="Orbit · Community team")], accent="#5145cd"),
    "newsletter": template("Monthly newsletter", "The Field Notes monthly digest", "Three ideas for a more creative week.",
        [block("brand", text="FIELD NOTES     /     JOURNAL", size=15, color="#27483c"),
         block("hero", label="ISSUE  01     •     THE MONTHLY EDIT", text="The art of\nslowing down", body="A little more room for curiosity.",
               background="#214d40", color="#fff4d5", size=46),
         block("heading", text="Inside this issue", space=20),
         block("columns", left_title="01   In focus", left="How short walks can change the way we work.",
               right_title="02   On the shelf", right="Five new books worth making time for."),
         block("divider"), block("button", text="Read the journal", radius=1),
         block("footer", text="Field Notes · Editorial desk")], accent="#214d40", font="Georgia", paper="#fffcf3"),
    "launch": template("Product launch", "Introducing Studio 2.0", "One workspace for every idea.",
        [block("brand", text="STUDIO®", size=22), block("hero", label="INTRODUCING", text="Studio 2.0",
              body="Create together. Ship faster.", background="#16181f", color="#b7fd68", size=60, space=54),
         block("heading", text="A better place to build", space=22),
         block("text", text="Bring your team into one workspace. Review drafts side by side and turn feedback into your next release."),
         block("button", text="Explore what's new ↗"), block("divider"),
         block("columns", left_title="Shared boards", left="Plan every step together.", right_title="Fast reviews", right="Keep feedback in one place."),
         block("footer", text="Studio · Product updates")], accent="#171921"),
    "invite": template("Event invitation", "You're invited to Design Sessions", "Save your seat for our live workshop.",
        [block("brand", text="Forma  /  Live", align="center"),
         block("hero", label="ONLINE WORKSHOP", text="Design\nSessions", body="September 18   •   10 AM UTC",
               background="#ffd8bd", color="#702510", align="center", size=52),
         block("text", text="Join our design team for a live walkthrough and Q&A. Bring your questions and a project to share.", align="center", space=22),
         block("button", text="Reserve my seat", align="center", radius=25),
         block("divider"), block("footer", text="Forma · Events team")], accent="#bd3e13"),
    "offer": template("Special offer", "Your weekend offer is here", "Use your code at checkout.",
        [block("brand", text="muse", size=26, align="center", color="#791b47"),
         block("hero", label="WEEKEND EXCLUSIVE", text="25% OFF", body="Use code WEEKEND at checkout.",
               background="#762444", color="#ffe6ec", size=62, align="center", space=50),
         block("heading", text="A treat for you, {firstname|friend}", align="center", space=20),
         block("text", text="Pick your favorites from the new collection. This offer ends Sunday at midnight.", align="center"),
         block("button", text="Shop the collection", align="center"), block("footer", text="Muse · Customer care")],
         accent="#762444", paper="#fff7fa", font="Georgia"),
    "blank": template("Untitled email", "", "", [block("heading", text="Your headline"), block("text")]),
}
