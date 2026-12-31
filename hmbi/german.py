"""The labels a phone shows, in German (hmbi#175): by their English word, so a new one is one line."""

DE = {
    "Added": "Hinzugefügt",
    "All day": "Ganztägig",
    "Calendar": "Kalender",
    "Calendar rule (RFC 5545), read only when Repeats is Custom.": "Kalenderregel (RFC 5545), gilt nur bei eigener Wiederholung.",
    "Custom": "Benutzerdefiniert",
    "Custom rule": "Eigene Regel",
    "Dates to skip": "Auszulassende Tage",
    "Delete": "Löschen",
    "Documents": "Dokumente",
    "Done": "Erledigt",
    "Due": "Fällig",
    "Edit": "Bearbeiten",
    "Ends": "Ende",
    "Event": "Termin",
    "Events": "Termine",
    "Every day": "Jeden Tag",
    "Every month": "Jeden Monat",
    "Every two weeks": "Alle zwei Wochen",
    "Every week": "Jede Woche",
    "Every year": "Jedes Jahr",
    "File": "Datei",
    "Never": "Nie",
    "New document": "Neues Dokument",
    "New event": "Neuer Termin",
    "New task": "Neue Aufgabe",
    "Notes": "Notizen",
    "One day a line, such as 2027-01-31. For something that repeats.": "Ein Datum pro Zeile, zum Beispiel 2027-01-31. Für wiederkehrende Einträge.",
    "Original": "Original",
    "Place": "Ort",
    "Repeat": "Wiederholung",
    "Repeats": "Wiederholt sich",
    "Size, bytes": "Größe, Bytes",
    "Starts": "Beginn",
    "Tasks": "Aufgaben",
    "Title": "Titel",
    "Type": "Typ",
}


def german(node):
    """Every label also in German (hmbi#175). A label the table does not know stays as it is, and
    tests/test_german.py names it."""
    if isinstance(node, dict):
        out = {k: german(v) for k, v in node.items()}
        if isinstance(node.get("en"), str) and "de" not in node and node["en"] in DE:
            out["de"] = DE[node["en"]]
        return out
    if isinstance(node, (list, tuple)):
        return [german(v) for v in node]
    return node
