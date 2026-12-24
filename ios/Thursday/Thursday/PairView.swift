import SwiftUI

/// First run: connect this phone to his THURSDAY. The pairing link from Settings → Devices does it in one tap (it opens
/// the app); typing the address is the fallback.
struct PairView: View {
    @Environment(AppModel.self) private var model
    @State private var address = ""

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                Image("Mark")
                    .resizable()
                    .frame(width: 88, height: 88)
                    .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
                    .padding(.top, 48)
                Text("THURSDAY")
                    .font(.system(size: 13, weight: .semibold))
                    .kerning(3)
                Text("Connect this iPhone to THURSDAY.")
                    .font(.system(size: 34, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                Text("Your voice and camera only ever go to your Mac at home.")
                    .font(.system(size: 17))
                    .foregroundStyle(.secondary)
                VStack(alignment: .leading, spacing: 0) {
                    step("1", "Open THURSDAY in Safari")
                    step("2", "Settings, then Devices")
                    step("3", "Tap Pair the iPhone app")
                }
                if model.pairing {
                    ProgressView("Pairing…")
                }
                Divider().padding(.vertical, 4)
                Text("Or type its address")
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(.secondary)
                TextField("thursday.your-tailnet.ts.net", text: $address)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    .padding(14)
                    .background(RoundedRectangle(cornerRadius: 14).fill(Color.primary.opacity(0.06)))
                    .onSubmit { model.use(address: address) }
                Button {
                    model.use(address: address)
                } label: {
                    Text("Connect")
                        .font(.system(size: 17, weight: .semibold))
                        .frame(maxWidth: .infinity, minHeight: 54)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color("Ink"))
                .foregroundStyle(Color("Ground"))
                .clipShape(Capsule())
                .disabled(address.trimmingCharacters(in: .whitespaces).isEmpty)
                if let error = model.error {
                    Text(error)
                        .font(.system(size: 15))
                        .foregroundStyle(Color(red: 0.88, green: 0.24, blue: 0.19))
                }
            }
            .padding(.horizontal, 28)
            .padding(.bottom, 40)
        }
        .background(Color("Ground").ignoresSafeArea())
        .foregroundStyle(Color("Ink"))
    }

    private func step(_ n: String, _ text: String) -> some View {
        HStack(spacing: 16) {
            Text("0\(n)").font(.system(size: 13, weight: .medium, design: .monospaced)).foregroundStyle(.secondary)
            Text(text).font(.system(size: 17))
            Spacer()
        }
        .padding(.vertical, 13)
        .overlay(alignment: .bottom) { Rectangle().fill(Color.primary.opacity(0.1)).frame(height: 1) }
    }
}
