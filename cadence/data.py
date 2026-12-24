"""Synthetic subscribers and journeys. No real people, no Salesforce connection."""

SUBSCRIBERS = {
    "A": {"name": "Ananya Rao", "consent": True, "sends_this_week": 0},
    "B": {"name": "Bilal Qureshi", "consent": True, "sends_this_week": 1},
    "C": {"name": "Chitra Menon", "consent": True, "sends_this_week": 0},
    "D": {"name": "Dev Patel", "consent": False, "sends_this_week": 0},
    "E": {"name": "Esha Kulkarni", "consent": True, "sends_this_week": 2},
    "F": {"name": "Farhan Sheikh", "consent": True, "sends_this_week": 0},
    "G": {"name": "Gauri Joshi", "consent": True, "sends_this_week": 2},
    "H": {"name": "Harsh Verma", "consent": True, "sends_this_week": 0},
}

# Priority order: a cart reminder is time-sensitive, a renewal has a date, a welcome can wait a day.
JOURNEYS = [
    {"id": "cart", "name": "Abandoned cart reminder", "priority": 1,
     "brief": "Remind shoppers who left a basket in the last 24 hours.",
     "audience": ["A", "C", "D", "H"]},
    {"id": "renewal", "name": "Membership renewal notice", "priority": 2,
     "brief": "Tell members whose membership is due within 7 days.",
     "audience": ["A", "F", "E"]},
    {"id": "welcome", "name": "Newsletter welcome", "priority": 3,
     "brief": "Welcome people who joined the newsletter yesterday.",
     "audience": ["A", "B", "G", "H"]},
]

WEEKLY_CAP = 2
