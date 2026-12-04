import SwiftUI
import LayLifeCore

struct JournalView: View {
    @AppStorage("food-api-address") private var address = ""
    @State private var selectedDate = Date()
    @State private var entries: [DiaryEntry] = []
    @State private var problem: String?
    @State private var loaded = false
    @State private var adding = false
    @State private var showSettings = false
    @State private var draftAddress = ""
    @State private var settingsError: String?

    private var dayKey: String { DiaryDay.key(for: selectedDate) }
    private var dayEntries: [DiaryEntry] {
        entries.filter { $0.day == dayKey }.sorted { $0.time < $1.time }
    }

    var body: some View {
        NavigationStack {
            List {
                Section { controls }
                Section { metrics }
                Section {
                    if dayEntries.isEmpty { Text("尚无记录").foregroundStyle(.secondary) }
                    ForEach(dayEntries) { entry in
                        NavigationLink { detail(entry) } label: { row(entry) }
                            .accessibilityAction(named: "删除") { remove(ids: [entry.id]) }
                    }
                    .onDelete { remove(ids: Set($0.map { dayEntries[$0].id })) }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(Color(.systemGroupedBackground))
            .navigationTitle("饮食日记")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        draftAddress = JournalFoodService.usesBundledCatalog(address) ? "" : address
                        settingsError = nil
                        showSettings = true
                    } label: { Image(systemName: "gearshape") }
                    .accessibilityLabel("设置")
                }
                ToolbarItem(placement: .bottomBar) {
                    Button { adding = true } label: { Label("添加", systemImage: "plus") }
                        .frame(maxWidth: .infinity)
                        .disabled(!loaded)
                }
            }
            .sheet(isPresented: $adding) {
                AddFoodView(address: address, day: dayKey) { entry in
                    var next = entries
                    next.append(entry)
                    try persist(next)
                }
            }
            .sheet(isPresented: $showSettings) { settings }
            .alert("未能完成", isPresented: shownProblem) {
                Button("好", role: .cancel) { problem = nil }
            } message: { Text(problem ?? "") }
            .task { reload() }
        }
        .tint(.indigo)
        .environment(\.locale, Locale(identifier: "zh_CN"))
    }

    private var controls: some View {
        HStack(spacing: 12) {
            Button { shift(-1) } label: { Image(systemName: "chevron.left") }
                .accessibilityLabel("前一天")
            DatePicker("日期", selection: $selectedDate, displayedComponents: .date)
                .datePickerStyle(.compact)
                .labelsHidden()
                .accessibilityLabel("日期")
                .layoutPriority(1)
            Button { shift(1) } label: { Image(systemName: "chevron.right") }
                .accessibilityLabel("后一天")
            Button("今天") { selectedDate = Date() }
        }
        .buttonStyle(.borderless)
    }

    private var metrics: some View {
        LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible())], spacing: 12) {
            ForEach(NutrientKey.allCases, id: \.self) { tile($0) }
        }
        .listRowInsets(EdgeInsets(top: 8, leading: 0, bottom: 8, trailing: 0))
        .listRowBackground(Color.clear)
    }

    private func tile(_ key: NutrientKey) -> some View {
        let total = DailyTotal.calculate(key, entries: dayEntries)
        let allMissing = total.measured == 0 && total.missing > 0
        let tone: Color = key == .protein || key == .carbohydrate ? .teal : .indigo
        return VStack(alignment: .leading, spacing: 6) {
            Label(key.label, systemImage: symbol(key))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(tone)
                .lineLimit(1)
                .minimumScaleFactor(0.7)
            Text(allMissing ? "—" : present(total.known))
                .font(.title2.weight(.semibold))
                .monospacedDigit()
            Text("\(key.unit) · 缺 \(total.missing)")
                .font(.caption)
                .foregroundStyle(total.missing > 0 ? Color.orange : Color.secondary)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(key.label) \(allMissing ? "无可用数值" : present(total.known) + " " + key.unit)，缺失 \(total.missing) 条")
    }

    private func row(_ entry: DiaryEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(entry.detail.food.name)
                Spacer()
                Text("\(present(entry.grams, scale: 2)) 克")
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
            }
            FoodSourceText(food: entry.detail.food)
        }
        .accessibilityElement(children: .combine)
        .accessibilityHint("查看营养与来源")
    }

    private func detail(_ entry: DiaryEntry) -> some View {
        List {
            Section {
                LabeledContent("克", value: present(entry.grams, scale: 2))
                FoodSourceText(food: entry.detail.food)
                LabeledContent("版本", value: entry.detail.version)
                Link("查看官方数据", destination: entry.detail.officialURL)
                    .font(.footnote)
                    .lineLimit(1)
            }
            Section {
                ForEach(entry.detail.nutrients, id: \.key) { nutrient in
                    VStack(alignment: .leading, spacing: 2) {
                        LabeledContent(nutrient.label, value: amount(entry, nutrient))
                        note(nutrient)
                    }
                }
            }
        }
        .navigationTitle(entry.detail.food.name)
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder private func note(_ nutrient: Nutrient) -> some View {
        let text = [nutrient.per100g.map { "每100克 \($0)" }, nutrient.sourceNutrientCode]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
        if !text.isEmpty {
            Text(text).font(.caption).foregroundStyle(.secondary)
        }
    }

    private func amount(_ entry: DiaryEntry, _ nutrient: Nutrient) -> String {
        guard let value = entry.amount(nutrient.key) else { return "缺失" }
        return "\(present(value, scale: 2)) \(nutrient.unit)"
    }

    private var settings: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("HTTPS 服务地址", text: $draftAddress)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        .onSubmit(commitAddress)
                } footer: {
                    Text("留空时使用本机食物目录，无需联网。")
                }
                if let settingsError {
                    Text(settingsError).font(.footnote).foregroundStyle(.red)
                }
            }
            .navigationTitle("设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { showSettings = false }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { commitAddress() }
                }
            }
        }
        .presentationDetents([.medium])
    }

    private var shownProblem: Binding<Bool> {
        Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })
    }

    private func symbol(_ key: NutrientKey) -> String {
        switch key {
        case .energy: "flame.fill"
        case .protein: "fish.fill"
        case .fat: "drop.fill"
        case .carbohydrate: "leaf.fill"
        }
    }

    private func present(_ value: Decimal, scale: Int = 1) -> String {
        var source = value
        var rounded = Decimal()
        NSDecimalRound(&rounded, &source, scale, .plain)
        return rounded.formatted(.number.precision(.fractionLength(0...scale)))
    }

    private func shift(_ days: Int) {
        selectedDate = Calendar.current.date(byAdding: .day, value: days, to: selectedDate) ?? selectedDate
    }

    private func reload() {
        do {
            entries = try DiaryStore.deviceStore().load()
            loaded = true
        } catch {
            problem = error.localizedDescription
        }
    }

    private func persist(_ next: [DiaryEntry]) throws {
        try DiaryStore.deviceStore().save(next)
        entries = next
    }

    private func remove(ids: Set<UUID>) {
        var next = entries
        next.removeAll { ids.contains($0.id) }
        do { try persist(next) } catch { problem = error.localizedDescription }
    }

    private func commitAddress() {
        let trimmed = draftAddress.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            if JournalFoodService.usesBundledCatalog(trimmed) {
                address = ""
            } else {
                _ = try FoodClient(address: trimmed)
                address = trimmed
            }
            showSettings = false
        } catch {
            settingsError = "地址无效"
        }
    }
}

struct FoodSourceText: View {
    let food: FoodSummary

    var body: some View {
        let title = [food.sourceTitle, food.sourceCode].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
        VStack(alignment: .leading, spacing: 2) {
            if !title.isEmpty { Text(title) }
            if let state = food.state, !state.isEmpty {
                Text(["raw": "生", "cooked": "熟"][state] ?? state)
            }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
