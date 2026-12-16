import { apiRequest } from "./client";

export interface BackupRecord {
  id: string | null;
  name: string;
  kind: string;
  created_at: string | null;
  size_bytes: number;
  restorable: boolean;
  issue: string | null;
}

export interface BackupList {
  backups: BackupRecord[];
}

export interface BackupCreateResult {
  id: string;
  name: string;
  kind: string;
  created_at: string;
  size_bytes: number;
}

export interface RestoreStage {
  restore_id: string;
  message: string;
}

export function listBackups(signal?: AbortSignal): Promise<BackupList> {
  return apiRequest<BackupList>("/api/v1/backups", { signal });
}

export function createManualBackup(): Promise<BackupCreateResult> {
  return apiRequest<BackupCreateResult>("/api/v1/backups", { method: "POST" });
}

export function stageBackupRestore(backupId: string): Promise<RestoreStage> {
  return apiRequest<RestoreStage>("/api/v1/backups/restore", {
    method: "POST",
    body: { backup_id: backupId },
  });
}
