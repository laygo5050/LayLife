# 官方原档字段核实

下列字段名来自本地完整原档，各表以 FDC 食物 ID 及 USDA 营养素 ID 关联。

## SR Legacy CSV

- food_update_log_entry.csv — id, description, last_updated
- sr_legacy_food.csv — fdc_id, NDB_number
- food_nutrient_source.csv — id, code, description
- food_attribute_type.csv — id, name, description
- measure_unit.csv — id, name
- food_nutrient_conversion_factor.csv — id, fdc_id
- nutrient.csv — id, name, unit_name, nutrient_nbr, rank
- food_nutrient_derivation.csv — id, code, description, source_id
- food_attribute.csv — id, fdc_id, seq_num, food_attribute_type_id, name, value
- food.csv — fdc_id, data_type, description, food_category_id, publication_date
- food_protein_conversion_factor.csv — food_nutrient_conversion_factor_id, value
- food_category.csv — id, code, description
- all_downloaded_table_record_counts.csv — Table, Number of Records
- food_nutrient.csv — id, fdc_id, nutrient_id, amount, data_points, derivation_id, min, max, median, footnote, min_year_acquired
- retention_factor.csv — id, code, food_group_id, description
- food_calorie_conversion_factor.csv — food_nutrient_conversion_factor_id, protein_value, fat_value, carbohydrate_value
- food_portion.csv — id, fdc_id, seq_num, amount, measure_unit_id, portion_description, modifier, gram_weight, data_points, footnote, min_year_acquired

## Foundation Foods 2026 年 10 月 JSON

顶层键为 FoundationFoods，食物记录的键包括 dataType, description, fdcId, foodAttributes, foodCategory, foodClass, foodNutrients, foodPortions, inputFoods, isHistoricalReference, ndbNumber, nutrientConversionFactors, publicationDate, scientificName。

以下为营养数据、份量和所属分类的真实字段示例。保留源字段、定义和单位。

```json
{
  "foodNutrient": {
    "type": "FoodNutrient",
    "id": 2219707,
    "nutrient": {
      "id": 1120,
      "number": "334",
      "name": "Cryptoxanthin, beta",
      "rank": 7460,
      "unitName": "µg"
    },
    "dataPoints": 1,
    "foodNutrientDerivation": {
      "code": "A",
      "description": "Analytical",
      "foodNutrientSource": {
        "id": 1,
        "code": "1",
        "description": "Analytical or derived from analytical"
      }
    },
    "median": 3.0,
    "amount": 3.0
  },
  "foodPortion": {
    "id": 118804,
    "value": 2.0,
    "measureUnit": {
      "id": 1001,
      "name": "tablespoon",
      "abbreviation": "tbsp"
    },
    "modifier": "",
    "gramWeight": 33.9,
    "sequenceNumber": 1,
    "minYearAcquired": 2015,
    "amount": 2.0
  },
  "foodCategory": {
    "description": "Legumes and Legume Products"
  }
}
```
