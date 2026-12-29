---
name: "kb-images"
description: "Get pending images described in review/images/descriptions.yaml and import the descriptions: you write them when copilot.vision is enabled, otherwise the user does. Use when images wait for a description, or the user has described some."
---
1. Run `kbmail images import`. It takes over the descriptions that are already in `review/images/descriptions.yaml`,
   builds the raw files that waited for them, and says how many images are still pending. None: you are done.
2. Look at `copilot.vision` (`kbmail config show copilot`).

   **`false`**: don't interpret the images. Tell the user how many there are, that the preview of
   `review/images/REVIEW.md` shows them, and that they can fill in `description` in `review/images/descriptions.yaml`
   (or `skip: true` for an irrelevant one), or just tell you here what an image shows. Write what they tell you into
   the file word for word. Go on when they are done.

   **`true`**: for each entry in `review/images/descriptions.yaml` with an empty `description` and
   `type: image`, look at the image file in `review/images/` and write a description useful for a knowledge
   base: what kind of image (screenshot, chart, architecture diagram, photo, table), the main content
   (boxes and arrows, axis names and trends, key numbers and labels, error messages verbatim), and what it
   shows in the context given. If the image is decorative or irrelevant set `skip: true`. If you cannot
   read it reliably, write only what is certain ("Screenshot of a form, text not readable"), so that the mail doesn't
   wait for it, and add a question:
   `kbmail questions add "What does image <id> show?" --context "<context from the YAML>" --step kb-images`.
3. Run `kbmail images import` again.
