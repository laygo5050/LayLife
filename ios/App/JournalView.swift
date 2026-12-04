import SwiftUI
import LayLifeCore

struct JournalView: View {
    @AppStorage("food-api-address") private var address = JournalFoodService.defaultAddress
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var selectedDate = Date()
    @State private var entries: [DiaryEntry] = []
    @State private var problem: String?
    @State private var loaded = false
    @State private var adding = false
    @State private var showingPhotoPreview = false
    @State private var manualAfterPreview = false
    @State private var showSettings = false
    @State private var draftAddress = ""
    @State private var settingsError: String?

    private var dayKey: String { DiaryDay.key(for: selectedDate) }
    private var lookupAddress: String { JournalFoodService.preferredAddress(address) }
    private var dayEntries: [DiaryEntry] {
        entries.filter { $0.day == dayKey }.sorted { $0.time < $1.time }
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    VStack(spacing: 12) {
                        Button { showingPhotoPreview = true } label: {
                            Label("拍照识别", systemImage: "camera")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.large)
                        .disabled(!loaded)
                        .accessibilityHint("界面预览")
                        Button { adding = true } label: {
                            Label("手动记餐", systemImage: "plus")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                        .disabled(!loaded)
                    }
                    .listRowInsets(EdgeInsets())
                    .listRowBackground(Color.clear)
                }
                Section { controls }
                Section("营养总计") {
                    nutrientModules
                        .listRowInsets(EdgeInsets())
                        .listRowBackground(Color.clear)
                }
                Section("饮食记录") {
                    if dayEntries.isEmpty { Text("尚无记录").foregroundStyle(.secondary) }
                    ForEach(dayEntries) { entry in
                        NavigationLink { detail(entry) } label: { row(entry) }
                            .accessibilityAction(named: "删除") { remove(ids: [entry.id]) }
                    }
                    .onDelete { remove(ids: Set($0.map { dayEntries[$0].id })) }
                }
            }
            .listStyle(.insetGrouped)
            .navigationTitle("首页")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        draftAddress = JournalFoodService.usesBundledCatalog(lookupAddress) ? "" : lookupAddress
                        settingsError = nil
                        showSettings = true
                    } label: { Image(systemName: "gearshape") }
                    .accessibilityLabel("设置")
                }
            }
            .sheet(isPresented: $showingPhotoPreview, onDismiss: continueToManualEntry) {
                photoPreview
            }
            .sheet(isPresented: $adding) {
                AddFoodView(address: lookupAddress, day: dayKey) { entry in
                    var next = entries
                    next.append(entry)
                    try persist(next)
                }
            }
            .sheet(isPresented: $showSettings) { settings }
            .alert("未能完成", isPresented: shownProblem) {
                Button("好", role: .cancel) { problem = nil }
            } message: { Text(problem ?? "") }
            .task {
                reload()
                #if DEBUG
                if ProcessInfo.processInfo.arguments.contains("--preview-food-camera") {
                    showingPhotoPreview = true
                }
                #endif
            }
        }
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

    private var nutrientModules: some View {
        let secondaryLayout = dynamicTypeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 12))
            : AnyLayout(HStackLayout(alignment: .top, spacing: 12))

        return VStack(spacing: 12) {
            nutrientModule("能量与宏量营养素", keys: [.energy, .protein, .fat, .carbohydrate])
            secondaryLayout {
                nutrientModule("膳食纤维", keys: [.fiber])
                nutrientModule("维生素", keys: [.vitaminC])
            }
            nutrientModule("矿物质", keys: [.sodium, .potassium, .calcium, .iron])
        }
    }

    private func nutrientModule(_ title: String, keys: [NutrientKey]) -> some View {
        let columns = keys.count > 1 && !dynamicTypeSize.isAccessibilitySize ? 2 : 1
        return VStack(alignment: .leading, spacing: 12) {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 12, alignment: .leading), count: columns),
                      alignment: .leading, spacing: 12) {
                ForEach(keys, id: \.self) { key in
                    VStack(alignment: .leading, spacing: 4) {
                        if keys.count > 1 || key.label != title {
                            Text(key.label).font(.subheadline).foregroundStyle(.secondary)
                        }
                        Text(nutrientSummary(key)).font(.body.weight(.medium)).monospacedDigit()
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 20))
    }

    private func nutrientSummary(_ key: NutrientKey) -> String {
        let total = DailyTotal.calculate(key, entries: dayEntries)
        if total.measured == 0 && total.missing > 0 { return "—" }
        let amount = "\(present(total.known)) \(key.unit)"
        guard total.missing > 0 else { return amount }
        return "\(amount) · 缺 \(total.missing)"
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

    private var photoPreview: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 20) {
                    CameraPreviewFrame()
                    Text("界面预览")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Button {
                        manualAfterPreview = true
                        showingPhotoPreview = false
                    } label: {
                        Label("手动记餐", systemImage: "plus")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(!loaded)
                }
                .padding(24)
                .frame(maxWidth: .infinity)
            }
            .navigationTitle("拍照识别")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { showingPhotoPreview = false }
                }
            }
        }
        .presentationDetents([.large, .medium])
        .presentationDragIndicator(.visible)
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

    private func continueToManualEntry() {
        guard manualAfterPreview else { return }
        manualAfterPreview = false
        adding = true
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

private struct CameraPreviewFrame: View {
    var body: some View {
        ZStack {
            Image(systemName: "viewfinder")
                .font(.system(size: 170, weight: .ultraLight))
            Image(systemName: "camera")
                .font(.system(size: 32, weight: .light))
        }
        .foregroundStyle(.secondary)
        .frame(width: 180, height: 240)
        .accessibilityHidden(true)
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
