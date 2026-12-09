import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { WorkspaceContentOutline } from "@workspace/workspace/ui/shared/WorkspaceContentOutline";

describe("WorkspaceContentOutline layout", () => {
  it("centers the reading column in a balanced three-column grid when outline items exist", () => {
    const { container } = render(
      <WorkspaceContentOutline
        label="概括目录"
        items={[
          { id: "sec-1", label: "1. 课程背景", depth: 2 },
          { id: "sec-2", label: "2. 核心概念", depth: 2 },
        ]}
        activeItemId="sec-1"
      >
        <article>
          <h1>导读</h1>
        </article>
      </WorkspaceContentOutline>,
    );

    const grid = container.querySelector(".\\@container > div");
    const aside = container.querySelector("aside");
    const contentWrapper = screen.getByRole("article").parentElement;

    expect(grid.className).not.toContain("ml-auto");
    expect(grid.className).toContain("@[650px]:grid-cols-[minmax(0,1fr)_min(48rem,calc(100%_-_12.5rem))_minmax(12.5rem,1fr)]");
    expect(grid.className).toContain("@[760px]:grid-cols-[minmax(0,1fr)_min(48rem,calc(100%_-_13.5rem))_minmax(13.5rem,1fr)]");
    expect(aside.className).toContain("@[650px]:col-start-3");
    expect(aside.className).toContain("@[650px]:justify-self-end");
    expect(contentWrapper.className).toContain("@[650px]:col-start-2");
  });

  it("centers content within max-w-3xl when there are no outline items", () => {
    render(
      <WorkspaceContentOutline label="概括目录" items={[]}>
        <article>
          <h1>无目录导读</h1>
        </article>
      </WorkspaceContentOutline>,
    );

    const wrapper = screen.getByRole("article").parentElement;
    expect(wrapper.className).toContain("mx-auto");
    expect(wrapper.className).toContain("max-w-3xl");
  });
});
