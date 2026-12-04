SELECT v.source_code AS dataset,
       f.food_key AS fdc_id,
       n.row_key AS nutrient_row_id,
       n.source_nutrient_key AS nutrient_id,
       n.raw_value,
       n.raw_unit
FROM food_nutrients AS n
JOIN data_source_versions AS v ON v.id = n.version_id
JOIN foods AS f ON f.id = n.food_id
WHERE (v.source_code, v.version) IN (('sr', '2018-04'), ('foundation', '2026-10-29'))
