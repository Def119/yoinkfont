def contextual_crops(extraction, rules):
    """Resolve saved choices against the currently reviewed glyph slots."""
    slots = {slot["character"]: slot for slot in extraction["glyphs"] if slot["selected"]}
    resolved = {}
    for pair, candidate_id in sorted(rules.items()):
        first, second = pair
        if first not in slots or second not in slots:
            continue
        target = slots[second]
        for candidate in target["candidates"]:
            if candidate["id"] == candidate_id and candidate_id != target["selected"]:
                resolved[pair] = candidate
                break
    return resolved
