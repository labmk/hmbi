"""The labels a phone shows, in German (hmbi#175): by their English word, so a new one is one line."""

DE = {
    "Added": "Hinzugefügt",
    "All day": "Ganztägig",
    "Calendar": "Kalender",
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
    "File": "Datei",
    "New document": "Neues Dokument",
    "New event": "Neuer Termin",
    "New task": "Neue Aufgabe",
    "Notes": "Notizen",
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
