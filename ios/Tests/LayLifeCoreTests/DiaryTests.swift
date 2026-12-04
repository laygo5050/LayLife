import Foundation
import XCTest
import LayLifeCore

final class DiaryTests: XCTestCase {
    private let day = "2026-12-04"

    func testMeasuredZeroAndMissingRemainDistinct() throws {
        let item = try entry(protein: "3.1", carbohydrate: "0")
        let missing = try entry(protein: nil, carbohydrate: nil)
        XCTAssertEqual(item.amount(.protein), Decimal(string: "4.65"))
        XCTAssertEqual(item.amount(.carbohydrate), 0)
        XCTAssertNil(missing.amount(.carbohydrate))
        let total = DailyTotal.calculate(.protein, entries: [item, missing])
        XCTAssertEqual(total.known, Decimal(string: "4.65"))
        XCTAssertEqual(total.measured, 1)
        XCTAssertEqual(total.missing, 1)
    }

    func testSnapshotRoundTripAndDeletion() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = DiaryStore(fileURL: folder.appendingPathComponent("journal.json"))
        XCTAssertTrue(try store.load().isEmpty)
        let first = try entry(protein: "3.1", carbohydrate: "41.0")
        let next = try entry(protein: "3.1", carbohydrate: "41.0", day: "2026-12-05")
        try store.save([first, next])
        let loaded = try store.load()
        XCTAssertEqual(loaded.map(\.id), [first.id, next.id])
        XCTAssertEqual(loaded.filter { $0.day == day }.count, 1)
        XCTAssertEqual(loaded.first?.detail.version, "2026-12-04")
        XCTAssertEqual(loaded.first?.detail.food.foodKey, "A0550601")
        XCTAssertEqual(loaded.first?.amount(.carbohydrate), Decimal(string: "61.5"))
        try store.save(loaded.filter { $0.id != first.id })
        XCTAssertEqual(try store.load().map(\.id), [next.id])
    }

    func testInvalidPortionAndUntrustedAddressAreRejected() throws {
        let value = try entry(protein: "3.1", carbohydrate: nil)
        XCTAssertThrowsError(try DiaryEntry(day: day, detail: value.detail, grams: 0))
        XCTAssertThrowsError(try DiaryEntry(day: day, detail: value.detail, grams: -1))
        XCTAssertThrowsError(try FoodClient(address: "http://example.com"))
        XCTAssertThrowsError(try FoodClient(address: "https://user:password@example.com"))
        XCTAssertNoThrow(try FoodClient(address: "http://127.0.0.1:8765"))
        XCTAssertNoThrow(try FoodClient(address: "https://example.com/api"))
    }

    func testLiveApiReportRecomputesOneDay() throws {
        guard let path = ProcessInfo.processInfo.environment["LAYLIFE_API_VERIFICATION_REPORT"] else {
            throw XCTSkip("Set LAYLIFE_API_VERIFICATION_REPORT to the real API acceptance JSON")
        }
        struct Report: Decodable {
            let entries: [Serving]
        }
        struct Serving: Decodable {
            let grams: Decimal
            let snapshot: FoodDetail
        }
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        let report = try JSONDecoder().decode(Report.self, from: data)
        let entries = try report.entries.map { try DiaryEntry(day: day, detail: $0.snapshot, grams: $0.grams) }
        XCTAssertEqual(entries.count, 3)
        let expected = [NutrientKey.energy: "428.5", .protein: "29.97",
                        .fat: "3.44", .carbohydrate: "68.14"]
        for (key, value) in expected {
            let total = DailyTotal.calculate(key, entries: entries)
            XCTAssertEqual(total.known, Decimal(string: value))
            XCTAssertEqual(total.measured, 3)
            XCTAssertEqual(total.missing, 0)
        }
    }

    private func entry(protein: String?, carbohydrate: String?, day: String? = nil) throws -> DiaryEntry {
        let data = try JSONSerialization.data(withJSONObject: [
            "food": ["source_code": "tfda", "food_key": "A0550601", "name": "白饭", "state": "cooked"],
            "version": "2026-12-04",
            "official_url": "https://data.gov.tw/dataset/8543",
            "nutrients": [
                ["key": "protein", "label": "蛋白质", "unit": "g", "per_100g": protein as Any? ?? NSNull()],
                ["key": "carbohydrate", "label": "碳水化合物", "unit": "g", "per_100g": carbohydrate as Any? ?? NSNull()]
            ]
        ])
        let detail = try JSONDecoder().decode(FoodDetail.self, from: data)
        return try DiaryEntry(day: day ?? self.day, detail: detail, grams: 150)
    }
}
