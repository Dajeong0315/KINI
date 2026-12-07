"""Daily reference values and adult EER from the 2025 KDRIs, corrected f4 edition."""

import math


# Inclusive minimum age, male (energy, protein), female (energy, protein), sodium CDRR.
# KDRIs Korean summary, printed pages xii, xiii and xix.
REFERENCE_ROWS = (
    (3, (1400, 25), (1400, 25), 1500),
    (6, (1700, 35), (1500, 35), 1700),
    (9, (2000, 50), (1800, 45), 2000),
    (12, (2500, 60), (2000, 55), 2300),
    (15, (2700, 65), (2000, 55), 2300),
    (19, (2600, 65), (2000, 55), 2300),
    (30, (2500, 65), (1900, 50), 2300),
    (50, (2200, 60), (1700, 50), 2300),
    (65, (2000, 60), (1600, 50), 1900),
    (75, (1900, 60), (1500, 50), 1800),
)

# KDRIs volume 1, printed pages 16–17 and 27–28. Height is in metres.
ADULT_EER = {
    'male': (662, 9.53, 15.91, 539.6),
    'female': (354, 6.91, 9.36, 726),
}
ACTIVITY_FACTORS = {
    'sedentary': (1.00, 1.00),
    'low_active': (1.11, 1.12),
    'active': (1.25, 1.27),
    'very_active': (1.48, 1.45),
}


def _positive(value):
    return value is not None and math.isfinite(value) and value > 0


def effective_targets(profile, stored):
    targets = {}
    sources = {}
    sex = profile['reference_sex']
    age = profile['age']
    if sex in ADULT_EER and age >= REFERENCE_ROWS[0][0]:
        _, male, female, sodium = next(row for row in reversed(REFERENCE_ROWS) if age >= row[0])
        energy, protein = male if sex == 'male' else female
        targets.update(energy_kcal=energy, protein_g=protein, sodium_mg=sodium)
        sources = dict.fromkeys(targets, 'kdri_table')

        height = profile['height_cm']
        weight = profile['weight_kg']
        activity = ACTIVITY_FACTORS.get(profile['activity_level'])
        # A height entered in metres belongs to the reference-table fallback until corrected.
        if age >= 19 and activity and _positive(height) and height > 3 and _positive(weight):
            base, age_factor, weight_factor, height_factor = ADULT_EER[sex]
            factor = activity[0 if sex == 'male' else 1]
            estimate = base - age_factor * age + factor * (weight_factor * weight + height_factor * height / 100)
            if _positive(estimate):
                targets['energy_kcal'] = estimate
                sources['energy_kcal'] = 'kdri_formula'

    for row in stored:
        nutrient = row['nutrient']
        if _positive(row['amount']) and (row['source_type'] != 'demo' or nutrient not in targets):
            targets[nutrient] = row['amount']
            sources[nutrient] = row['source_type']
    return targets, sources


def macronutrient_ranges(profile):
    """Apply the KINI planning ranges to the effective daily energy goal."""
    targets = profile['targets']
    sources = profile['target_sources']
    energy = targets.get('energy_kcal')
    demo = sources.get('energy_kcal') == 'demo'
    if profile['age'] < 3 or not _positive(energy):
        return {}
    if profile['reference_sex'] not in ADULT_EER and not demo:
        return {}

    # Team policy 6.6 combines carbohydrate and protein RNI with the 2025 KDRI energy ranges.
    ranges = {}
    carbohydrate_min = max(130, energy * 0.50 / 4)
    carbohydrate_max = energy * 0.65 / 4
    if 'carbohydrate_g' not in targets and carbohydrate_min <= carbohydrate_max:
        ranges['carbohydrate_g'] = {'min': carbohydrate_min, 'max': carbohydrate_max}
    protein_reference = targets.get('protein_g')
    if sources.get('protein_g') in ('kdri_table', 'demo') and _positive(protein_reference):
        protein_min = max(protein_reference, energy * 0.10 / 4)
        protein_max = energy * 0.20 / 4
        if protein_min <= protein_max:
            ranges['protein_g'] = {'min': protein_min, 'max': protein_max}
    if 'fat_g' not in targets:
        ranges['fat_g'] = {'min': energy * 0.15 / 9, 'max': energy * 0.30 / 9}
    return ranges


def profile_goals(profile):
    """Compute current goals while retaining explicitly stored targets."""
    current = profile.get('targets', {})
    sources = profile.get('target_sources', {})
    targets, target_sources = effective_targets(profile, (
        {'nutrient': key, 'amount': amount, 'source_type': sources.get(key, 'configured')}
        for key, amount in current.items()
    ))
    goals = {'targets': targets, 'target_sources': target_sources}
    ranges = macronutrient_ranges({**profile, **goals})
    return {**goals, 'target_ranges': {key: ranges[key] for key in ('carbohydrate_g', 'fat_g') if key in ranges}}


def nutrition_profiles(db, household_id, member_ids=None):
    selected = tuple(member_ids) if member_ids is not None else None
    if selected == ():
        return
    clause = ' AND m.id IN (' + ','.join('?' for _ in selected) + ')' if selected is not None else ''
    params = (household_id, *(selected or ()))
    stored = {}
    for row in db.execute('''SELECT t.member_id, t.nutrient, t.amount, t.source_type
        FROM member_nutrition_targets t JOIN members m ON m.id=t.member_id WHERE m.household_id=?''' + clause, params):
        stored.setdefault(row['member_id'], []).append(row)
    for row in db.execute('''SELECT id, household_id, name, age, height_cm, weight_kg, activity_level, reference_sex
        FROM members m WHERE household_id=?''' + clause + ' ORDER BY id', params):
        profile = dict(row)
        targets, sources = effective_targets(profile, stored.get(row['id'], ()))
        yield {**profile, 'targets': targets, 'target_sources': sources}
