"""Edit one local watch at a time without replacing the other wallets."""
from . import imports, wallets, watch


def current(db, asset):
    row = db.execute("SELECT addresses FROM watches WHERE asset=?", (asset,)).fetchone()
    names = wallets.labels(db, asset)
    return {s: names.get(s, "") for s in row[0].split()} if row else {}


def change(db, asset, form, session):
    data = current(db, asset)
    if imports.digest(data) != form.get("revision"):
        raise ValueError("Plånböckerna har ändrats. Ladda om sidan och kontrollera listan.")
    action = form.get("action")
    key = form.get("target", "")
    target = next((s for s in data if wallets.field(s) == key), None)
    if action not in ("add", "edit", "remove", "rename_group", "remove_group") or (action != "add" and not target):
        raise ValueError("Välj en plånbok.")
    name = form.get("name", "").strip()
    if action not in ("remove", "remove_group") and (not name or len(name) > 40 or not name.isprintable()):
        raise ValueError("Ange ett namn med 1–40 synliga tecken.")
    if action in ("remove", "remove_group", "rename_group"):
        members = [target]
        if action.endswith("_group"):
            if not data[target]:
                raise ValueError("Välj en namngiven plånbok.")
            members = [s for s in data if data[s] == data[target]]
        if action == "rename_group":
            for spec in members:
                data[spec] = name
        else:
            if form.get("confirm") != "yes":
                raise ValueError("Bekräfta att bevakningen ska tas bort.")
            for spec in members:
                del data[spec]
    else:
        raw = form.get("addresses", "").strip()
        if action == "edit" and not raw:
            data[target] = name
        else:
            entries = raw.replace(",", " ").split()
            if not entries or len(entries) > 40 or (action == "edit" and len(entries) != 1):
                raise ValueError("Ange en publik adress per rad. Vid byte kan du ange en enda adress.")
            watch.addresses(asset, raw)
            cards = watch.discovery.preview(raw) if asset == "BTC" else []
            if cards:
                signature = imports.digest(entries)
                context = imports.digest([asset, action, key, name, data, signature])
                if (session.get("checked") != signature or session.get("manage_key") != context
                        or not form.get("confirm_keys")):
                    session["checked"] = signature
                    session["manage_key"] = context
                    return cards
                for card in cards:
                    i = card["index"]
                    purpose = form.get(f"format_{i}")
                    if purpose == "skip":
                        entries[i] = ""
                    elif purpose in card["options"]:
                        entries[i] = purpose + ":" + entries[i].split(":")[-1]
                    else:
                        raise ValueError("Välj format för varje nytt konto.")
            elif form.get("confirm_keys"):
                raise ValueError("Listan ändrades. Börja om.")
            new = watch.addresses(asset, " ".join(entries))
            if not new:
                raise ValueError("Inga nya konton valdes. Bevakningen är oförändrad.")
            if target and action == "edit":
                del data[target]
            if new.intersection(data) or len(new) != sum(bool(s) for s in entries):
                raise ValueError("Adressen finns redan. Ändra det befintliga kontot i stället.")
            data.update(dict.fromkeys(new, name))
    watch.configure(db, asset, " ".join(data), names=data, replaced=target if action=="edit" else None)
    session.pop("checked", None)
    session.pop("manage_key", None)
    watch.WAKE.set()
    return None
