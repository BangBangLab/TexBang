import { LabMembersBody } from "../lab/LabShareSheet";
import { useStore } from "../store";

/** The People drawer: lab collaborators, roles, live cursors, and agent tokens. */
export default function PeoplePanel({ onLeft }: {
  inviteNonce?: number;
  onLeft: () => void;
}) {
  const projectId = useStore((s) => s.projectId) ?? "";
  return (
    <div
      className="flex min-h-0 flex-1 flex-col overflow-y-auto px-3 py-2"
      data-testid="lab-people-panel"
    >
      <LabMembersBody projectId={projectId} onLeft={onLeft} showLive />
    </div>
  );
}
