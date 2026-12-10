import { type Collaborator, useStore } from "../store";
import { Pressable } from "../ui/controls";

/** Who else is in this project, and whether they are working. */
export default function Collaborators({ onOpen }: {
  /** Open the People drawer. */
  onOpen?: () => void;
}) {
  const people = useStore((s) => s.collaborators);
  const connection = useStore((s) => s.connection);

  if (!people.length && connection !== "offline") {
    return null;
  }

  return (
    <div className="relative flex shrink-0 items-center gap-1.5 pr-2 pl-1.5">
      {connection === "offline" ? (
        <span
          className="t-micro flex items-center gap-1.25 text-warn"
          data-testid="sync-offline"
        >
          <span className="font-medium">offline</span>
          <span className="text-ink-3">
            what you type is kept here until it reconnects
          </span>
        </span>
      ) : null}

      {people.length ? (
        <Pressable
          className="flex items-center gap-0.75"
          aria-label={`${people.length} other ${
            people.length === 1 ? "person" : "people"
          } in this project`}
          title="Who is in this project"
          data-testid="collaborators"
          onClick={onOpen}
        >
          {people.slice(0, 4).map((person) => (
            <Initial key={person.clientId} person={person} />
          ))}
          {people.length > 4 ? (
            <span className="t-micro text-ink-3">+{people.length - 4}</span>
          ) : null}
        </Pressable>
      ) : null}
    </div>
  );
}

function Initial({ person }: { person: Collaborator }) {
  const where = person.path ? ` in ${person.path}` : "";
  return (
    <span
      title={`${person.name}${where}${person.active ? ", writing" : ""}`}
      className="grid h-4.5 w-4.5 place-items-center rounded-full text-badge leading-none font-medium"
      style={{
        background: person.active ? person.colour : "transparent",
        border: `1px solid ${person.colour}`,
        color: person.active ? "#141715" : person.colour,
      }}
    >
      {(person.name.trim()[0] || "?").toUpperCase()}
    </span>
  );
}
