import Foundation

public struct OfflineFoodCatalog: Sendable {
    private struct ArchiveRow: Decodable {
        let detail: FoodDetail
        let aliases: [String]
        let preferredAliases: [String]

        private enum CodingKeys: String, CodingKey {
            case detail, aliases
            case preferredAliases = "preferred_aliases"
        }
    }

    private struct IndexedFood: Sendable {
        let detail: FoodDetail
        let preferredTerms: [String]
        let terms: [String]
    }

    private enum MatchRank: Int, CaseIterable {
        case preferredExact, exact, prefix, substring
    }

    private let foods: [IndexedFood]
    private let detailsByID: [String: FoodDetail]

    public init(contentsOf url: URL) throws {
        let rows = try JSONDecoder().decode([ArchiveRow].self, from: Data(contentsOf: url))
        var foods: [IndexedFood] = []
        var detailsByID: [String: FoodDetail] = [:]
        foods.reserveCapacity(rows.count)
        for row in rows {
            let id = row.detail.food.id
            guard detailsByID[id] == nil else { continue }
            let preferredTerms = Self.indexTerms(row.preferredAliases)
            let terms = Self.indexTerms([row.detail.food.name] + row.aliases + row.preferredAliases)
            foods.append(IndexedFood(detail: row.detail, preferredTerms: preferredTerms, terms: terms))
            detailsByID[id] = row.detail
        }
        self.foods = foods
        self.detailsByID = detailsByID
    }

    public func search(_ query: String) throws -> [FoodSummary] {
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return [] }
        guard text.count <= 300 else { throw FoodClientError.longQuery }
        let needle = Self.normalized(text)
        guard !needle.isEmpty else { return [] }
        let limit = 20
        var matches = Array(repeating: [FoodSummary](), count: MatchRank.allCases.count)
        for food in foods {
            guard let rank = rank(food, matching: needle), matches[rank.rawValue].count < limit else { continue }
            matches[rank.rawValue].append(food.detail.food)
        }
        return Array(matches.joined().prefix(limit))
    }

    public func detail(_ food: FoodSummary) throws -> FoodDetail {
        guard let detail = detailsByID[food.id] else { throw FoodClientError.notFound }
        return detail
    }

    private func rank(_ food: IndexedFood, matching query: String) -> MatchRank? {
        if food.preferredTerms.contains(query) { return .preferredExact }
        if food.terms.contains(query) { return .exact }
        if food.terms.contains(where: { $0.hasPrefix(query) }) { return .prefix }
        if food.terms.contains(where: { $0.contains(query) }) { return .substring }
        return nil
    }

    private static func indexTerms(_ values: [String]) -> [String] {
        var terms: [String] = []
        var seen = Set<String>()
        for value in values {
            let term = normalized(value)
            guard !term.isEmpty, seen.insert(term).inserted else { continue }
            terms.append(term)
        }
        return terms
    }

    private static func normalized(_ text: String) -> String {
        text.replacingOccurrences(of: "\u{3000}", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .folding(
                options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
                locale: Locale(identifier: "en_US_POSIX")
            )
    }
}

public actor FoodLookup {
    private let catalogURL: URL?
    private let allowLoopback: Bool
    private var cachedCatalog: OfflineFoodCatalog?

    public init(catalogURL: URL?, allowLoopback: Bool) {
        self.catalogURL = catalogURL
        self.allowLoopback = allowLoopback
    }

    public static func usesBundledCatalog(_ address: String, allowLoopback: Bool) -> Bool {
        let text = address.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return true }
        guard let parts = URLComponents(string: text),
              let scheme = parts.scheme?.lowercased(),
              let host = parts.host?.lowercased() else { return false }
        if scheme == "https" { return false }
        let loopback = ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
        return loopback && !allowLoopback
    }

    public func search(_ query: String, address: String) async throws -> [FoodSummary] {
        if Self.usesBundledCatalog(address, allowLoopback: allowLoopback) {
            return try loadCatalog().search(query)
        }
        return try await FoodClient(address: address).search(query)
    }

    public func detail(_ food: FoodSummary, address: String) async throws -> FoodDetail {
        if Self.usesBundledCatalog(address, allowLoopback: allowLoopback) {
            return try loadCatalog().detail(food)
        }
        return try await FoodClient(address: address).detail(food)
    }

    private func loadCatalog() throws -> OfflineFoodCatalog {
        if let cachedCatalog { return cachedCatalog }
        guard let catalogURL else { throw FoodClientError.notFound }
        let catalog = try OfflineFoodCatalog(contentsOf: catalogURL)
        cachedCatalog = catalog
        return catalog
    }
}
