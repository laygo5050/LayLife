import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum FoodClientError: Error, LocalizedError {
    case invalidAddress, invalidFood, longQuery, notFound, invalidResponse

    public var errorDescription: String? {
        switch self {
        case .invalidAddress: "请输入 HTTPS 接口地址，或使用本机调试地址。"
        case .invalidFood: "食物编号无效。"
        case .longQuery: "搜索词最多 300 个字符。"
        case .notFound: "该食物暂时无法查询。"
        case .invalidResponse: "食物服务返回了无法识别的数据。"
        }
    }
}

public struct FoodClient: Sendable {
    private let baseURL: URL
    private let session: URLSession

    public init(address: String) throws {
        guard let parts = URLComponents(string: address),
              let host = parts.host?.lowercased(), !host.isEmpty,
              let scheme = parts.scheme?.lowercased(),
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              let address = parts.url else { throw FoodClientError.invalidAddress }
        let isLocal = ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
        guard scheme == "https" || (scheme == "http" && isLocal) else { throw FoodClientError.invalidAddress }

        baseURL = address
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 12
        configuration.timeoutIntervalForResource = 20
        configuration.httpShouldSetCookies = false
        session = URLSession(configuration: configuration)
    }

    public func search(_ query: String) async throws -> [FoodSummary] {
        struct SearchResponse: Decodable { let results: [FoodSummary] }
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return [] }
        guard text.count <= 300 else { throw FoodClientError.longQuery }
        let response: SearchResponse = try await request(
            ["v1", "foods"], query: [URLQueryItem(name: "q", value: text)]
        )
        return response.results
    }

    public func detail(_ food: FoodSummary) async throws -> FoodDetail {
        let valid = #"^[a-zA-Z0-9_-]+$"#
        guard food.sourceCode.range(of: valid, options: .regularExpression) != nil,
              food.foodKey.range(of: valid, options: .regularExpression) != nil else {
            throw FoodClientError.invalidFood
        }
        return try await request(
            ["v1", "foods", food.sourceCode, food.foodKey], query: [URLQueryItem(name: "expanded", value: "true")]
        )
    }

    private func request<T: Decodable>(_ segments: [String], query: [URLQueryItem] = []) async throws -> T {
        let endpoint = segments.reduce(baseURL) { $0.appendingPathComponent($1) }
        guard var parts = URLComponents(url: endpoint, resolvingAgainstBaseURL: false) else {
            throw FoodClientError.invalidAddress
        }
        parts.queryItems = query.isEmpty ? nil : query
        guard let url = parts.url else { throw FoodClientError.invalidAddress }
        let (data, response) = try await session.data(from: url)
        guard let http = response as? HTTPURLResponse else { throw FoodClientError.invalidResponse }
        if http.statusCode == 404 { throw FoodClientError.notFound }
        guard http.statusCode == 200 else { throw FoodClientError.invalidResponse }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw FoodClientError.invalidResponse
        }
    }
}
