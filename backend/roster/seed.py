"""Fictional sample data: 36 employees, 5 pods, 30 brands (24 single-owner, 6 shared)."""

PROCESSES = [("CS", "Customer Support"), ("ACC", "Abandoned Cart"), ("RET", "Retention"),
             ("NDR", "NDR Management"), ("SOC", "Social Replies")]

NAMES = [
    # pod leads E01-E05
    "Aarav Mehta", "Diya Sharma", "Kabir Nair", "Isha Kapoor", "Rohan Iyer",
    # single-brand owners E06-E19
    "Ananya Rao", "Vivaan Gupta", "Meera Joshi", "Arjun Singh", "Sara Khan", "Aditya Verma",
    "Nisha Pillai", "Yash Kulkarni", "Priya Das", "Karan Malhotra", "Tanvi Shah", "Imran Sheikh",
    "Pooja Menon", "Dev Bhatt",
    # shared-brand staff E20-E33
    "Ritika Sen", "Sameer Ali", "Neha Agarwal", "Harsh Vora", "Zoya Mirza", "Manav Reddy",
    "Kavya Nambiar", "Nikhil Jain", "Shreya Ghosh", "Farhan Qureshi", "Aisha Thomas", "Om Prakash",
    "Lavanya Suresh", "Gaurav Saxena",
    # relief associates E34-E36
    "Ruhi Chawla", "Parth Desai", "Simran Kaur",
]


def build() -> dict:
    pods = [dict(id=f"P{i}", name=n, lead_id=f"E{i:02d}") for i, n in
            enumerate(["Falcon", "Orca", "Panther", "Koala", "Lynx"], 1)]
    offs = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    pod_of = {}
    for i in range(1, 6):
        pod_of[i] = i
    for n, i in enumerate(range(6, 20)):
        pod_of[i] = n % 5 + 1
    shared_groups = [["E20", "E21"], ["E22", "E23"], ["E24", "E25"],
                     ["E26", "E27", "E28"], ["E29", "E30", "E31"], ["E32", "E33"]]
    for g, members in enumerate(shared_groups):
        for e in members:
            pod_of[int(e[1:])] = g % 5 + 1
    for n, i in enumerate(range(34, 37)):
        pod_of[i] = n * 2 % 5 + 1

    employees = [dict(id=f"E{i:02d}", name=name, pod_id=f"P{pod_of[i]}", max_days=6,
                      preferred_off="Sun" if i <= 5 else offs[i % 7], capacity=100)
                 for i, name in enumerate(NAMES, 1)]

    brands, requirements, assignments = [], [], []

    def brand(name):
        bid = f"B{len(brands) + 1:02d}"
        brands.append(dict(id=bid, name=name))
        return bid

    def requirement(bid, proc, cal, load, min_staff=1, special="", shift="General"):
        rid = f"R{len(requirements) + 1:03d}"
        requirements.append(dict(id=rid, brand_id=bid, process_id=proc, calendar=cal, shift=shift,
                                 min_staff=min_staff, special_min=special, load=load))
        return rid

    def assign(rid, eid, role="primary"):
        assignments.append(dict(id=f"A{len(assignments) + 1:03d}", requirement_id=rid,
                                employee_id=eid, role=role))

    # 24 single-owner brands. E06-E10 own two brands each.
    single_names = [
        "Aurora Skincare", "BrewCraft Coffee", "Nimbus Sleep", "Verde Organics", "Kiln & Clay",
        "Stride Footwear", "Lumen Lighting", "PetPal Foods", "Zest Nutrition", "Harbor Home",
        "Fable Kids", "Orbit Audio", "Saffron Kitchen", "Trailhead Gear", "Muslin & Co",
        "Pixel Accessories", "Bloom Florals", "Ironclad Fitness", "Cocoa Route", "Willow Wellness",
        "Peak Eyewear", "Terra Tea", "Nova Haircare", "Quill Stationery",
    ]
    owners = ["E06", "E06", "E07", "E07", "E08", "E08", "E09", "E09", "E10", "E10",
              "E11", "E12", "E13", "E14", "E15", "E16", "E17", "E18", "E19",
              "E01", "E02", "E03", "E04", "E05"]
    double = {"E06", "E07", "E08", "E09", "E10"}
    relief = ["E34", "E35", "E36"]
    calendars = ["365", "NO_PH", "NO_SUN_PH", "NO_SUN_PH"]
    for i, (name, owner) in enumerate(zip(single_names, owners)):
        bid = brand(name)
        cal = calendars[i % 4]
        pod = int(next(e for e in employees if e["id"] == owner)["pod_id"][1])
        parts = [("CS", 25), ("ACC", 20)] if owner in double else [("CS", 25), ("NDR", 15), ("RET", 10)]
        if i % 3 == 0 and owner not in double:
            parts = parts[:2]
        for proc, load in parts:
            rid = requirement(bid, proc, cal, load)
            assign(rid, owner)
            lead = f"E{pod:02d}"
            if owner != lead:
                assign(rid, lead, "backup")
            assign(rid, relief[i % 3], "backup")
            assign(rid, relief[(i + 1) % 3], "backup")

    # 6 shared brands
    shared = ["MetroMart", "Glow Theory", "UrbanThread", "FreshBox", "VoltRide", "Cradle Baby"]
    s = [brand(n) for n in shared]

    def team(bid, proc, cal, load, primaries, backups=(), **kw):
        rid = requirement(bid, proc, cal, load, **kw)
        for e in primaries:
            assign(rid, e)
        for e in backups:
            assign(rid, e, "backup")

    # MetroMart: separate processes, different calendars
    team(s[0], "CS", "365", 60, ["E20"], ["E21", "E34"])
    team(s[0], "ACC", "NO_SUN_PH", 40, ["E21"], ["E20", "E35"])
    # Glow Theory: overlapping CS with a higher Monday minimum
    team(s[1], "CS", "365", 50, ["E22", "E23"], ["E35"], special="Mon=2")
    team(s[1], "RET", "NO_SUN_PH", 30, ["E23"], ["E22"])
    # UrbanThread
    team(s[2], "CS", "365", 55, ["E24"], ["E25", "E36"])
    team(s[2], "NDR", "NO_PH", 40, ["E25"], ["E24", "E36"])
    # FreshBox: three people, three processes, evening social desk
    team(s[3], "CS", "365", 60, ["E26"], ["E27", "E34"])
    team(s[3], "ACC", "NO_PH", 40, ["E27"], ["E26", "E28", "E34"])
    team(s[3], "SOC", "365", 60, ["E28"], ["E35"], shift="Evening")
    # VoltRide: two people needed on CS every day
    team(s[4], "CS", "365", 50, ["E29", "E30", "E31"], ["E36"], min_staff=2)
    team(s[4], "NDR", "NO_SUN_PH", 35, ["E31"], ["E29", "E30"])
    # Cradle Baby
    team(s[5], "CS", "NO_PH", 55, ["E32"], ["E33", "E34"])
    team(s[5], "ACC", "NO_SUN_PH", 30, ["E33"], ["E32"])
    team(s[5], "RET", "NO_SUN_PH", 30, ["E33"], ["E32"])

    holidays = [dict(date=d, name=n) for d, n in [
        ("2027-01-01", "New Year's Day"), ("2027-01-26", "Republic Day"),
        ("2027-05-01", "Labour Day"), ("2027-08-15", "Independence Day"),
        ("2027-10-02", "Gandhi Jayanti"), ("2027-12-25", "Christmas")]]

    leaves = [dict(id=f"L{i:03d}", employee_id=e, start=a, end=b, type=t, status=st, note="")
              for i, (e, a, b, t, st) in enumerate([
                  ("E11", "2027-01-11", "2027-01-13", "leave", "approved"),
                  ("E22", "2027-01-18", "2027-01-19", "leave", "approved"),
                  ("E07", "2027-01-27", "2027-01-27", "comp-off", "approved"),
                  ("E29", "2027-01-05", "2027-01-06", "leave", "approved"),
                  ("E14", "2027-01-20", "2027-01-20", "leave", "pending")], 1)]

    # Someone whose own brands all close on Sunday naturally prefers Sunday off.
    calendar_of = {r["id"]: r["calendar"] for r in requirements}
    for e in employees:
        own = {calendar_of[a["requirement_id"]] for a in assignments
               if a["employee_id"] == e["id"] and a["role"] == "primary"}
        if own == {"NO_SUN_PH"}:
            e["preferred_off"] = "Sun"

    return dict(pods=pods, employees=employees, brands=brands,
                processes=[dict(id=i, name=n) for i, n in PROCESSES],
                requirements=requirements, assignments=assignments,
                leaves=leaves, holidays=holidays)
