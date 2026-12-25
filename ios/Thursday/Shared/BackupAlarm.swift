import AlarmKit
import Foundation

/// The iPhone's backup alarms (phase 2d, Thursday/BackupAlarms.swift). Shared with the widget extension, which draws
/// the snooze countdown's Live Activity.
@available(iOS 26.0, *)
struct BackupMeta: AlarmMetadata {}
