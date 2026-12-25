import ActivityKit
import AlarmKit
import SwiftUI
import WidgetKit

/// A backup alarm snoozed (Thursday/BackupAlarms.swift): the countdown to its next ring, on the lock screen and in the
/// Dynamic Island, in the Live Activity's look. AlarmKit shows the ringing screen itself.
@available(iOS 26.0, *)
struct BackupAlarmActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: AlarmAttributes<BackupMeta>.self) { context in
            HStack(spacing: 12) {
                Image(systemName: "alarm.fill").font(.system(size: 20, weight: .semibold)).foregroundStyle(Palette.signal)
                VStack(alignment: .leading, spacing: 2) {
                    Text("THURSDAY").font(.system(size: 12, weight: .semibold)).kerning(2.6).foregroundStyle(Palette.ink)
                    Text(words(context.state.mode)).font(.system(size: 13, weight: .medium)).foregroundStyle(Palette.muted)
                }
                Spacer()
                Remaining(mode: context.state.mode).font(.system(size: 34, weight: .light)).foregroundStyle(Palette.ink)
            }
            .padding(16)
            .activityBackgroundTint(Palette.ground)
            .activitySystemActionForegroundColor(Palette.ink)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Image(systemName: "alarm.fill").font(.system(size: 22, weight: .semibold)).foregroundStyle(Palette.signal)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Remaining(mode: context.state.mode).font(.system(size: 28, weight: .light))
                }
                DynamicIslandExpandedRegion(.bottom) {
                    Text(words(context.state.mode)).font(.system(size: 14, weight: .medium)).foregroundStyle(Palette.muted)
                }
            } compactLeading: {
                Image(systemName: "alarm.fill").foregroundStyle(Palette.signal)
            } compactTrailing: {
                Remaining(mode: context.state.mode).frame(maxWidth: 52)
            } minimal: {
                Image(systemName: "alarm.fill").foregroundStyle(Palette.signal)
            }
            .keylineTint(Palette.signal)
        }
    }

    private func words(_ mode: AlarmPresentationState.Mode) -> String {
        switch mode {
        case .countdown: return "Snoozed · rings again in"
        case .paused: return "Paused"
        default: return "Alarm"
        }
    }
}

@available(iOS 26.0, *)
private struct Remaining: View {
    let mode: AlarmPresentationState.Mode
    var body: some View {
        switch mode {
        case .countdown(let c):
            Text(timerInterval: Date.now...c.fireDate, countsDown: true).monospacedDigit().multilineTextAlignment(.trailing)
        default:
            Text(Date.now, style: .time).monospacedDigit()
        }
    }
}
