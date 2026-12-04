import Foundation
import XCTest
import LayLifeCore

final class OfflineFoodCatalogTests: XCTestCase {
    private var catalogURL: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("App/Resources/food-catalog.json")
    }

    func testPhoneWithLegacyDefaultSearchesWithoutServer() async throws {
        let lookup = FoodLookup(catalogURL: catalogURL, allowLoopback: false)
        for address in ["", "http://127.0.0.1:8765"] {
            let rows = try await lookup.search("玉米", address: address)
            let first = try XCTUnwrap(rows.first)
            XCTAssertEqual(first.foodKey, "A0400301")
            XCTAssertEqual(first.state, "raw")
            let detail = try await lookup.detail(first, address: address)
            XCTAssertEqual(detail.version, "2026-12-04")
            let portion = try DiaryEntry(day: "2026-12-04", detail: detail, grams: 150)
            XCTAssertEqual(portion.amount(.energy), Decimal(string: "160.5"))
            XCTAssertEqual(portion.amount(.protein), Decimal(string: "4.95"))
            XCTAssertEqual(portion.amount(.fiber), Decimal(string: "7.05"))
            XCTAssertEqual(portion.amount(.potassium), Decimal(string: "403.5"))
            XCTAssertEqual(portion.amount(.vitaminC), Decimal(string: "8.1"))
        }
    }

    func testAliasesAndProcessingStatesRemainDistinct() throws {
        let catalog = try OfflineFoodCatalog(contentsOf: catalogURL)
        let cooked = try XCTUnwrap(catalog.search("熟玉米").first)
        XCTAssertEqual(cooked.foodKey, "169999")
        XCTAssertEqual(cooked.state, "cooked")
        let pinyin = try catalog.search("YÚ MǏ")
        XCTAssertTrue(pinyin.contains { $0.id == "tfda|A0400301" })
        XCTAssertEqual(try catalog.search("土豆").first?.foodKey, "B0700201")
        XCTAssertEqual(try catalog.search("韭菜").first?.foodKey, "E2600201")
    }

    func testChoosingAnExplicitRemoteAddressKeepsNetworkMode() {
        XCTAssertFalse(FoodLookup.usesBundledCatalog("https://example.com", allowLoopback: false))
        XCTAssertFalse(FoodLookup.usesBundledCatalog("http://127.0.0.1:8765", allowLoopback: true))
        XCTAssertTrue(FoodLookup.usesBundledCatalog("http://[::1]:8765", allowLoopback: false))
        XCTAssertTrue(FoodLookup.usesBundledCatalog("   ", allowLoopback: true))
    }
}
