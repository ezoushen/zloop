---
name: huh
description: "The user lost track of the conversation: back up to what they missed and re-pitch it plainly, with a small text picture when the shape is the confusing part."
disable-model-invocation: true
argument-hint: "[<what lost you>] — defaults to the latest explanation"
---

# huh

First read: [explain](../explain/SKILL.md). Skip the runtime bootstrap and the host
session part: this command launches nothing.

Alias of [explain](../explain/SKILL.md) for one case: wait, you lost me. Back up to where I stopped following and re-pitch it by
[re-pitch what lost the reader](../../runtime/ask/ask.md#re-pitch-what-lost-the-reader):
the missing context first, then the point in plain words. Show it with the smallest view
only when the shape is what confused me. Change nothing else: no new work, no files.
