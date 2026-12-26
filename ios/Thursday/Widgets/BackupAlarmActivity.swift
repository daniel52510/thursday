import ActivityKit
import AlarmKit
import SwiftUI
import WidgetKit

/// A backup alarm snoozed (Thursday/BackupAlarms.swift): the time until it rings again, as big as the stand's clock, on the
/// lock screen and in the Dynamic Island. AlarmKit shows the ringing screen itself.
@available(iOS 26.0, *)
struct BackupAlarmActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: AlarmAttributes<BackupMeta>.self) { context in
            SnoozeCard(title: Text(context.attributes.presentation.alert.title), mode: context.state.mode)
                .activityBackgroundTint(Palette.ground)
                .activitySystemActionForegroundColor(Palette.ink)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    HStack(spacing: 8) {
                        Mark(size: 30)
                        Text(context.attributes.presentation.alert.title).font(.system(size: 14, weight: .medium)).foregroundStyle(Palette.muted).lineLimit(1)
                    }
                    .padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(snoozeWords(context.state.mode)).font(Look.small).foregroundStyle(Palette.muted)
                        Spacer()
                        Remaining(mode: context.state.mode).font(Look.serif(44)).foregroundStyle(Palette.ink)
                    }
                    .padding(.horizontal, 6)
                }
            } compactLeading: {
                Mark(size: 24)
            } compactTrailing: {
                Remaining(mode: context.state.mode).font(.system(size: 14, weight: .medium)).foregroundStyle(Palette.ink).frame(maxWidth: 46)
            } minimal: {
                Image(systemName: "alarm.fill").foregroundStyle(Palette.signal)
            }
            .keylineTint(Palette.signal)
        }
    }
}

@available(iOS 26.0, *)
private func snoozeWords(_ mode: AlarmPresentationState.Mode) -> String {
    switch mode {
    case .countdown(let c): return "Rings again at \(c.fireDate.formatted(Clock.format))"
    case .paused: return "Paused"
    default: return "Ringing"
    }
}

@available(iOS 26.0, *)
struct SnoozeCard: View {
    let title: Text
    let mode: AlarmPresentationState.Mode

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Mark(size: 26)
                title.font(Look.small).foregroundStyle(Palette.muted).lineLimit(1)
                Spacer()
            }
            HStack(alignment: .firstTextBaseline) {
                Remaining(mode: mode, leading: true).font(Look.serif(54)).kerning(-1.4).foregroundStyle(Palette.ink)
                Spacer(minLength: 8)
                Text(snoozeWords(mode)).font(Look.small).foregroundStyle(Palette.muted).lineLimit(1).layoutPriority(1)
            }
            if case .countdown(let c) = mode, c.startDate < c.fireDate {
                ProgressView(timerInterval: c.startDate...c.fireDate, countsDown: false) { EmptyView() } currentValueLabel: { EmptyView() }
                    .progressViewStyle(.linear).tint(Palette.signal).padding(.top, 4)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
    }
}

@available(iOS 26.0, *)
private struct Remaining: View {
    let mode: AlarmPresentationState.Mode
    var leading = false
    var body: some View {
        switch mode {
        case .countdown(let c):
            // never a range that ends before it starts: that crashes the card
            Text(timerInterval: min(.now, c.fireDate)...c.fireDate, countsDown: true).multilineTextAlignment(leading ? .leading : .trailing)
        default:
            Text(.currentDate, format: Clock.format)
        }
    }
}
