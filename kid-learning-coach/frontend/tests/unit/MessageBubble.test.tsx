import { render, screen } from "@testing-library/react";
import MessageBubble from "../../src/components/Chat/MessageBubble";
import type { ChatMessage } from "../../src/types/chat";

function build(partial: Partial<ChatMessage>): ChatMessage {
  return {
    id: "m1",
    role: "user",
    content: "hello",
    timestamp: 1,
    ...partial,
  };
}

describe("MessageBubble", () => {
  it("renders kid bubble right-aligned without avatar", () => {
    render(<MessageBubble message={build({ role: "user", content: "hi" })} isKid />);
    const item = screen.getByRole("listitem");
    expect(item).toHaveAttribute("aria-label", expect.stringMatching(/^You said: hi/));
    expect(item.querySelector("img")).toBeNull();
    expect(screen.getByText("hi")).toBeInTheDocument();
  });

  it("renders agent bubble with star avatar", () => {
    render(
      <MessageBubble
        message={build({ id: "a1", role: "assistant", content: "hey friend" })}
        isKid={false}
      />,
    );
    const item = screen.getByRole("listitem");
    expect(item).toHaveAttribute(
      "aria-label",
      expect.stringMatching(/^Buddy said: hey friend/),
    );
    expect(item.textContent).toContain("🌟");
  });

  it("renders an image thumbnail when imageThumb is set", () => {
    render(
      <MessageBubble
        message={build({
          imageThumb: "data:image/png;base64,AAA",
          content: "look",
        })}
        isKid
      />,
    );
    const img = screen.getByRole("img", { name: /Picture you shared/i });
    expect(img).toHaveAttribute("src", "data:image/png;base64,AAA");
  });
});
