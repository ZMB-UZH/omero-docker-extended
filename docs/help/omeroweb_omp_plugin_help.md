# Filename & Metadata Manager Help

Use this plugin to turn structured filenames into OMERO key-value metadata.
The usual workflow has two pages: choose what to process, then preview and
apply the parsed metadata.

## Select and Prepare

1. Choose a project.
2. Select one or more datasets.
3. Choose how filenames should be split or parsed.
4. Name the variables you want to create.
5. Continue to preview before writing anything to OMERO.

Use stable variable names such as `sample`, `condition`, `channel`, or `time`
when the metadata will be searched or reused later.

## Preview and Apply

Review the preview table carefully. It shows what values will be written for
each image.

If the preview is wrong, go back and adjust the separator, regex, or variable
order. Apply metadata only when the preview matches the filenames.

## Variable Sets

Save a variable set when you use the same filename pattern repeatedly. Reuse it
for later datasets to keep metadata consistent.

## AI-Assisted Parsing

Use **AI-assisted Regex expression** for one repeating separator pattern.
Use **AI-assisted filename parsing** to choose individual values for up to
200 images.

- Choose **Column numbers (no AI)** and enter `*` to review all fields, or
  choose a provider for suggestions. Click **Process**.
- Check **Shared fields** when filenames use different column orders. A
  dash means only some images have the field selected. Group images only
  if the field means the same thing in each one.
- Compare each row with its filename. Check leading zeros, channel labels,
  signs and units. Correct mistakes, click **Transfer**, then preview.

A suggestion can be plausible and wrong. Use **Local** if your deployment
keeps inference on site. External providers can receive sample filenames,
values and your instructions. Do not send sensitive data without approval.
Manual parsing does not require an AI account.

## Deleting Metadata

- `Delete plugin annotations` removes only verified plugin metadata.
- `Delete all annotations` removes all key-value pairs from the target images.
  Other images and datasets that share the same metadata keep their links.

Check the selected project, datasets and images first. If an operation reports
partial completion, review the affected images before running it again.

## If Something Looks Wrong

- No projects or datasets: check that your OMERO account can access them.
- Wrong preview values: adjust the parser and preview again.
- Job failed: reduce the selected scope and retry after reading the message.
- AI suggestions are poor: use manual parsing or clearer custom instructions.
