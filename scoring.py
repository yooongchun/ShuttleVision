"""Deterministic match timeline. A/B are physical ends; a switch changes team mapping."""

RULES = {0: None, 11: 15, 15: 21, 21: 30}


def timeline(info):
    target = info.get("target", 0)
    if target not in RULES:
        raise ValueError("不支持该赛制")
    a, b = info["initial"]
    games = [0, 0]
    swapped = False
    unknown = estimated = 0
    server = None

    def snap():
        return dict(
            a=a,
            b=b,
            games=games.copy(),
            swapped=swapped,
            unknown=unknown,
            estimated=estimated,
            server=server,
        )

    results = []
    next_game = False
    decider_changed = False
    for r in info["rallies"]:
        if next_game and max(games) < 2:
            a = b = 0
            swapped = not swapped
            next_game = False
        before = snap()
        end = r.get("winner") or r.get("suggestion") or "?"
        if max(games) >= 2:
            results.append(dict(before=before, after=before, team="-", finished=True))
            continue
        if end in ("A", "B"):
            team = "AB"[("AB".index(end) + swapped) % 2]
            server = team
            a += team == "A"
            b += team == "B"
            estimated += not bool(r.get("winner"))
            if target and ((max(a, b) >= target and abs(a - b) >= 2) or max(a, b) >= RULES[target]):
                games[int(b > a)] += 1
                next_game = True
            elif (
                target
                and games == [1, 1]
                and not decider_changed
                and max(a, b) >= (target + 1) // 2
            ):
                swapped = not swapped
                decider_changed = True
        else:
            team = end
            if end == "?":
                unknown += 1
                server = None
        results.append(dict(before=before, after=snap(), team=team, finished=False))
    return results
