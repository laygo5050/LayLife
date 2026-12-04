import Foundation

public enum DiaryError: Error, LocalizedError, Sendable {
    case invalidGrams, invalidDay, duplicateNutrients, corruptData

    public var errorDescription: String? {
        switch self {
        case .invalidGrams: "份量须大于 0 且不超过 10000 克。"
        case .invalidDay: "日期须为有效的 yyyy-MM-dd。"
        case .duplicateNutrients: "同一食物不能包含重复营养素。"
        case .corruptData: "日记文件无法读取或已损坏。"
        }
    }
}

public struct FoodSummary: Codable, Identifiable, Hashable, Sendable {
    public let sourceCode: String
    public let foodKey: String
    public let name: String
    public let state: String?
    public let sourceTitle: String?
    public var id: String { "\(sourceCode)|\(foodKey)" }

    public init(sourceCode: String, foodKey: String, name: String, state: String? = nil, sourceTitle: String? = nil) {
        self.sourceCode = sourceCode
        self.foodKey = foodKey
        self.name = name
        self.state = state
        self.sourceTitle = sourceTitle
    }

    private enum CodingKeys: String, CodingKey {
        case sourceCode = "source_code", foodKey = "food_key", name, state, sourceTitle = "source_title"
    }
}

public enum NutrientKey: String, CaseIterable, Codable, Sendable {
    case energy, protein, fat, carbohydrate
    case fiber, sodium, potassium, calcium, iron
    case vitaminC = "vitamin_c"

    public var label: String {
        switch self {
        case .energy: "能量"
        case .protein: "蛋白质"
        case .fat: "脂肪"
        case .carbohydrate: "碳水化合物"
        case .fiber: "膳食纤维"
        case .sodium: "钠"
        case .potassium: "钾"
        case .calcium: "钙"
        case .iron: "铁"
        case .vitaminC: "维生素 C"
        }
    }

    public var unit: String {
        switch self {
        case .energy: "kcal"
        case .protein, .fat, .carbohydrate, .fiber: "g"
        case .sodium, .potassium, .calcium, .iron, .vitaminC: "mg"
        }
    }

    fileprivate var maximumPer100g: Decimal {
        switch unit {
        case "kcal": 1_000
        case "mg": 100_000
        default: 100
        }
    }
}

public struct Nutrient: Codable, Sendable {
    public let key: NutrientKey
    public let label: String
    public let unit: String
    public let per100g: String?
    public let sourceNutrientCode: String?

    public init(key: NutrientKey, label: String, unit: String, per100g: String? = nil, sourceNutrientCode: String? = nil) {
        self.key = key
        self.label = label
        self.unit = unit
        self.per100g = per100g
        self.sourceNutrientCode = sourceNutrientCode
    }

    private enum CodingKeys: String, CodingKey {
        case key, label, unit, per100g = "per_100g", sourceNutrientCode = "source_nutrient_code"
    }
}

public struct FoodDetail: Codable, Sendable {
    public let food: FoodSummary
    public let version: String
    public let officialURL: URL
    public let nutrients: [Nutrient]

    public init(food: FoodSummary, version: String, officialURL: URL, nutrients: [Nutrient]) {
        self.food = food
        self.version = version
        self.officialURL = officialURL
        self.nutrients = nutrients
    }

    private enum CodingKeys: String, CodingKey {
        case food, version, nutrients, officialURL = "official_url"
    }
}

public struct DiaryEntry: Codable, Identifiable, Sendable {
    public let id: UUID
    public let day: String
    public let time: Date
    public let detail: FoodDetail
    public let grams: Decimal

    public init(day: String, detail: FoodDetail, grams: Decimal, id: UUID = UUID(), time: Date = Date()) throws {
        guard Self.validDay(day) else { throw DiaryError.invalidDay }
        guard !grams.isNaN, grams > 0, grams <= 10_000 else { throw DiaryError.invalidGrams }
        guard Set(detail.nutrients.map(\.key)).count == detail.nutrients.count else { throw DiaryError.duplicateNutrients }
        self.id = id
        self.day = day
        self.time = time
        self.detail = detail
        self.grams = grams
    }

    public func amount(_ key: NutrientKey) -> Decimal? {
        let matches = detail.nutrients.filter { $0.key == key }
        guard matches.count == 1, let per100g = Self.parsed(matches[0]) else { return nil }
        return per100g * grams / Decimal(100)
    }

    private static func parsed(_ nutrient: Nutrient) -> Decimal? {
        guard nutrient.unit == nutrient.key.unit,
              let raw = nutrient.per100g,
              raw.range(of: #"^[0-9]+(?:\.[0-9]+)?$"#, options: .regularExpression) != nil,
              let value = Decimal(string: raw, locale: Locale(identifier: "en_US_POSIX")),
              value >= 0, value <= nutrient.key.maximumPer100g else { return nil }
        return value
    }

    private static func validDay(_ day: String) -> Bool {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "yyyy-MM-dd"
        formatter.isLenient = false
        guard let date = formatter.date(from: day) else { return false }
        return formatter.string(from: date) == day
    }
}

public struct DiaryStore: Sendable {
    public let fileURL: URL

    public init(fileURL: URL) { self.fileURL = fileURL }

    public static func deviceStore() throws -> DiaryStore {
        let root = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
        let folder = root.appendingPathComponent("LayLife", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return DiaryStore(fileURL: folder.appendingPathComponent("diary.json"))
    }

    public func load() throws -> [DiaryEntry] {
        guard FileManager.default.fileExists(atPath: fileURL.path) else { return [] }
        do {
            let decoded = try JSONDecoder().decode([DiaryEntry].self, from: Data(contentsOf: fileURL))
            guard Set(decoded.map(\.id)).count == decoded.count else { throw DiaryError.corruptData }
            return try decoded.map {
                try DiaryEntry(day: $0.day, detail: $0.detail, grams: $0.grams, id: $0.id, time: $0.time)
            }
        } catch {
            throw DiaryError.corruptData
        }
    }

    public func save(_ entries: [DiaryEntry]) throws {
        try FileManager.default.createDirectory(at: fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        try JSONEncoder().encode(entries).write(to: fileURL, options: .atomic)
    }
}

public enum DiaryDay: Sendable {
    public static func key(for date: Date, calendar: Calendar = .current) -> String {
        var civilCalendar = Calendar(identifier: .gregorian)
        civilCalendar.timeZone = calendar.timeZone
        let parts = civilCalendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}

public struct DailyTotal: Sendable, Equatable {
    public let known: Decimal
    public let missing: Int
    public let measured: Int

    public static func calculate(_ key: NutrientKey, entries: [DiaryEntry]) -> DailyTotal {
        var known: Decimal = 0
        var missing = 0
        var measured = 0
        for entry in entries {
            guard let amount = entry.amount(key) else { missing += 1; continue }
            known += amount
            measured += 1
        }
        return DailyTotal(known: known, missing: missing, measured: measured)
    }
}
