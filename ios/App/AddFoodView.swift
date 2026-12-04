import SwiftUI
import LayLifeCore

enum JournalFoodService {
    #if targetEnvironment(simulator)
    static let allowsLoopback = true
    #else
    static let allowsLoopback = false
    #endif

    static let lookup = FoodLookup(
        catalogURL: Bundle.main.url(forResource: "food-catalog", withExtension: "json"),
        allowLoopback: allowsLoopback
    )

    static let defaultAddress: String = {
        guard let value = Bundle.main.object(forInfoDictionaryKey: "LayLifeFoodAPIBaseURL") as? String,
              URLComponents(string: value)?.scheme?.lowercased() == "https",
              (try? FoodClient(address: value)) != nil else { return "" }
        return value
    }()

    static func preferredAddress(_ address: String) -> String {
        if !address.isEmpty && usesBundledCatalog(address) {
            return defaultAddress
        }
        return address
    }

    static func usesBundledCatalog(_ address: String) -> Bool {
        FoodLookup.usesBundledCatalog(address, allowLoopback: allowsLoopback)
    }
}

struct AddFoodView: View {
    let address: String
    let day: String
    let onSave: (DiaryEntry) throws -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var matches: [FoodSummary] = []
    @State private var completedQuery = ""
    @State private var error: String?
    @State private var retry = 0
    @State private var useBundled = false

    private var term: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var lookupAddress: String { useBundled ? "" : address }

    var body: some View {
        NavigationStack {
            List {
                if term.isEmpty {
                    EmptyView()
                } else if completedQuery != term {
                    ProgressView("搜索中")
                } else if let error {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(error).foregroundStyle(.secondary)
                        Button("重试") {
                            completedQuery = ""
                            retry += 1
                        }
                        if !JournalFoodService.usesBundledCatalog(lookupAddress) {
                            Button("使用本机食物目录") {
                                completedQuery = ""
                                useBundled = true
                                retry += 1
                            }
                        }
                    }
                } else if matches.isEmpty {
                    ContentUnavailableView.search(text: term)
                } else {
                    ForEach(matches) { food in
                        NavigationLink(value: food) {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(food.name).font(.body.weight(.medium))
                                FoodSourceText(food: food)
                            }
                        }
                    }
                }
            }
            .navigationTitle("添加食物")
            .searchable(text: $query, prompt: "食物名或拼音")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
            .task(id: SearchRequest(query: term, attempt: retry)) { await search(term) }
            .navigationDestination(for: FoodSummary.self) { food in
                PortionView(address: lookupAddress, day: day, food: food) { entry in
                    try onSave(entry)
                    dismiss()
                }
            }
        }
    }

    private func search(_ requested: String) async {
        guard !requested.isEmpty else {
            matches = []
            completedQuery = ""
            error = nil
            return
        }
        do {
            try await Task.sleep(for: .milliseconds(250))
            let results = try await JournalFoodService.lookup.search(requested, address: lookupAddress)
            guard !Task.isCancelled, requested == term else { return }
            matches = results
            error = nil
        } catch {
            guard !Task.isCancelled, requested == term else { return }
            matches = []
            self.error = error.localizedDescription
        }
        completedQuery = requested
    }

    private struct SearchRequest: Equatable {
        let query: String
        let attempt: Int
    }
}

private struct PortionView: View {
    let address: String
    let day: String
    let food: FoodSummary
    let onSave: (DiaryEntry) throws -> Void

    @Environment(\.locale) private var locale
    @FocusState private var editingGrams: Bool
    @State private var detail: FoodDetail?
    @State private var enteredGrams = ""
    @State private var failure: String?
    @State private var saveError: String?
    @State private var saved = false
    @State private var retry = 0

    private var preview: DiaryEntry? {
        guard let detail,
              let grams = try? Decimal(enteredGrams.trimmingCharacters(in: .whitespacesAndNewlines),
                                      format: .number.locale(locale), lenient: false) else { return nil }
        return try? DiaryEntry(day: day, detail: detail, grams: grams)
    }

    var body: some View {
        Form {
            Section { FoodSourceText(food: food) }
            if let detail {
                Section("可食部分") {
                    HStack {
                        TextField("克数", text: $enteredGrams)
                            .keyboardType(.decimalPad)
                            .focused($editingGrams)
                            .accessibilityLabel("可食部分克数")
                        Text("克").foregroundStyle(.secondary)
                    }
                }
                Section("营养") {
                    ForEach(NutrientKey.allCases, id: \.self) { key in
                        LabeledContent(key.label, value: present(preview?.amount(key), unit: key.unit))
                    }
                }
                Section {
                    LabeledContent("数据版本", value: detail.version)
                    Link("查看官方数据", destination: detail.officialURL)
                }
                Button("加入日记", action: save)
                    .disabled(preview == nil || saved)
            } else if let failure {
                Text(failure).foregroundStyle(.secondary)
                Button("重试") { self.failure = nil; retry += 1 }
            } else {
                ProgressView("读取营养数据")
            }
        }
        .navigationTitle(food.name)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .keyboard) {
                Button("完成") { editingGrams = false }
            }
        }
        .task(id: retry) {
            do {
                let item = try await JournalFoodService.lookup.detail(food, address: address)
                guard !Task.isCancelled else { return }
                detail = item
            } catch {
                guard !Task.isCancelled else { return }
                failure = error.localizedDescription
            }
        }
        .alert("保存失败", isPresented: Binding(
            get: { saveError != nil }, set: { if !$0 { saveError = nil } }
        )) {
            Button("好", role: .cancel) { saveError = nil }
        } message: {
            Text(saveError ?? "")
        }
    }

    private func present(_ value: Decimal?, unit: String) -> String {
        guard let value else { return "—" }
        return value.formatted(.number.precision(.fractionLength(0...2))) + " " + unit
    }

    private func save() {
        guard !saved, let preview else { return }
        do {
            try onSave(preview)
            saved = true
        } catch {
            saveError = error.localizedDescription
        }
    }
}
