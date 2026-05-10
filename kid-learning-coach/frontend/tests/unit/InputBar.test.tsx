import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InputBar from "../../src/components/Chat/InputBar";

describe("InputBar", () => {
  it("sends text on Enter", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    const user = userEvent.setup();
    render(<InputBar onSend={onSend} onImage={onImage} />);
    const input = screen.getByLabelText(/Message Buddy/i);
    await user.type(input, "hi buddy{Enter}");
    expect(onSend).toHaveBeenCalledWith("hi buddy");
    expect(onImage).not.toHaveBeenCalled();
    expect((input as HTMLInputElement).value).toBe("");
  });

  it("sends text on Send button click", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    const user = userEvent.setup();
    render(<InputBar onSend={onSend} onImage={onImage} />);
    const input = screen.getByLabelText(/Message Buddy/i);
    await user.type(input, "hello");
    await user.click(screen.getByRole("button", { name: /send message/i }));
    expect(onSend).toHaveBeenCalledWith("hello");
  });

  it("disables send button when disabled prop is true", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    render(<InputBar onSend={onSend} onImage={onImage} disabled />);
    expect(screen.getByRole("button", { name: /send message/i })).toBeDisabled();
    expect(screen.getByLabelText(/Message Buddy/i)).toBeDisabled();
  });

  it("does not send empty text", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    const user = userEvent.setup();
    render(<InputBar onSend={onSend} onImage={onImage} />);
    await user.click(screen.getByRole("button", { name: /send message/i }));
    expect(onSend).not.toHaveBeenCalled();
  });

  it("shows image preview before sending and uploads on send", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    render(<InputBar onSend={onSend} onImage={onImage} />);

    const file = new File(["abc"], "homework.png", { type: "image/png" });
    const fileInput = screen.getByTestId("file-input") as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(screen.getByTestId("image-preview")).toBeInTheDocument();
    });
    expect(screen.getByText("homework.png")).toBeInTheDocument();
    expect(onImage).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /send message/i }));
    expect(onImage).toHaveBeenCalledTimes(1);
    expect(onImage.mock.calls[0][0].name).toBe("homework.png");
  });

  it("rejects oversized files with friendly error", async () => {
    const onSend = vi.fn();
    const onImage = vi.fn();
    render(<InputBar onSend={onSend} onImage={onImage} />);
    const big = new File([new Uint8Array(6 * 1024 * 1024)], "big.png", {
      type: "image/png",
    });
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [big] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/under 5 MB/);
    expect(onImage).not.toHaveBeenCalled();
  });
});
