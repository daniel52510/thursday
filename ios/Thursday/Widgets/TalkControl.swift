import AppIntents
import SwiftUI
import WidgetKit

/// Talk as a control (2026-12-24): Control Center, the two buttons at the bottom of the Lock Screen, and the Action
/// button on iPhones that have one.
struct TalkControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "io.github.daniel52510.thursday.talk") {
            ControlWidgetButton(action: TalkIntent()) {
                Label("Talk to THURSDAY", systemImage: "waveform")
            }
        }
        .displayName("Talk to THURSDAY")
        .description("Opens voice mode.")
    }
}
