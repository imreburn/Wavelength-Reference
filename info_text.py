"""Help text for the ⓘ icons in the configuration window.

Each text appears in its popup exactly as written: line breaks are kept, and
lines wrap on their own after about 80 characters. Leave a blank line between
paragraphs. Leading and trailing blank lines are dropped.

Wrap text in **double asterisks** to show it in bold; the asterisks aren't
shown. A line that starts with "- " is a bullet: the popup shows "•" in place
of the "-", and the bullet's wrapped lines line up under its text.
"""

PARAMETERS_INFO="""
**Wavelength ranges**

- A sweep can measure up to four wavelength ranges, Range 1 to Range 4. Each range has its own λ Start and λ Stop. All the other parameters are shared.

- Fill in the ranges in order, starting with Range 1. Leave both fields of an unused range blank.

- Each range must start more than two steps above the previous range's λ Stop, so the ranges go from shorter to longer wavelengths and can't overlap. Padding isn't counted.

- The ranges are swept one after another, each with all of its dynamic range scans. Log Count and Duration are shown for each range.

- In the graph window, each range has its own tab. With two or more ranges, an Overview tab comes first and shows every range on one wavelength axis.


**Step Size and Averaging Time**

- Averaging Time = (Step Size / Sweep Speed)

- The step size may be adjusted automatically so that the averaging time is a whole number of microseconds, between 25 µs and 10 s.

- If the step size is empty or 0, it's set to the smallest step the sweep speed allows (sweep speed × 25 µs).

- If the step size is adjusted, the field shows the new value in orange, with "Adjusted" next to it.


**λ Padding (pm)**

- Extra range added before the start wavelength and after the stop wavelength. The laser actually sweeps from (start - padding) to (stop + padding). The result is trimmed to the range from start to stop.

- With the N7778C, the default is 50 pm, the same as in Keysight IL software. Keysight IL doesn't let you change it, but here you can set it from 0 to 50 pm in 10 pm steps.

- With any other source, padding is fixed at 0 and the field is disabled.
"""


REFERENCE_INFO="""
**Using a reference**

- The most recent measurement taken without a reference can be used as the reference for later measurements. Check "Use Reference" to use it.

- Unchecking "Use Reference" stops using the reference but doesn't delete it. Check the box again to use it again. A new measurement taken while the box is unchecked replaces it.

- Press R to check or uncheck the box. This doesn't work while you're typing in a field.

- The reference and later measurements must use the same parameters. So clicking "Change" is taken to mean the parameters are about to change, and it deletes the reference right away. Then a new measurement should be taken before a reference can be used.


**Reference data**

The line under the checkbox shows whether there is data to use as a reference, and when it was measured.

- **No Data:** No data is available to use as a reference. This appears right after the program starts and after "Change" is clicked. The "Use Reference" checkbox is disabled.

- **Data Ready:** Measured data is available but isn't being used as the reference. Check "Use Reference" to use it.

- **In Use:** The reference is in use.

- The date and time after **measured** are when the reference measurement started, when Run was clicked. Its raw data file names use the same time, written as YYYY-MM-DD_hh-mm-ss.
"""


PASSFAIL_INFO = """
After each sweep, the program automatically detects peaks in the absorption spectrum. If the peak test is on, one peak is checked against the wavelength, depth, and width ranges you set. The result is shown in the graph window.


**Depth and width**

Each peak has two base points, one on each side (left and right). Depth and width (FWHM) are measured from a base level, and this program calculates them four ways:

- max: the base with the higher power, which gives the largest depth.
- min: the base with the lower power, which gives the smallest depth. This is the standard peak prominence, as in SciPy.
- avg: the average of the two bases.
- interp (experimental): the level at the peak's wavelength on a straight line between the two bases. Each base's level is first averaged over the 10 points on either side of it, not counting the base itself, to reduce noise. How this is calculated may change in a later version.

**Base** sets which one the peak test uses: max (the default), avg, min, or interp.


**Setting the criteria**

- Set a min and max for the peak wavelength, depth, and width, and choose a base.

- All fields are 0 by default. An empty field counts as 0.

- If you enter a min and leave the max at 0, the max is set to infinity. The field then shows "inf".

- To skip the depth or width check, leave both its min and max at 0.

- When every min and max is 0, the test is off.

- Like the other parameters, the criteria lock when you click Save and are stored in presets.

- Each range has its own column of criteria and its own Base, and its peaks are tested against them. The criteria of an unused range are ignored.


**How a peak is tested**

- The wavelength range selects which peak to test. If more than one peak falls inside it, the one with the largest depth (max base) is used. If no peak falls inside it, the test fails.

- Depth and width are then checked on that peak.

- Depth and width are checked on the peak the wavelength range selects, so they need a wavelength range. If you set depth or width without one, Save shows an error.
"""


AUTOSAVE_INFO="""
You can change this section anytime, even after Save. They aren't saved in presets and are kept until the program closes.


**Label**

- Check "Add Label/SN" (Keyboard shortcut: "A") to give each sweep a label: **a prefix followed by a counter.** The label is previewed next to the checkbox.

- You can leave out either the prefix or the counter, **but not both.** The prefix can be any text, even just numbers, but it can't contain \\ / : * ? " < > | or end with a space or a dot, because the label can become part of a file name.

- The counter is set with two fields: "Digits" and "Starting from". "Digits" sets how many digits the counter has, and 0 means no counter. The counter is padded with zeros, so 3 digits starting from 7 gives 007.

- "Digits" also sets the range for "Starting from". With 2 digits, for example, you can enter 0 to 99.

- **The counter automatically increases by 1 after each sweep finishes. Numbers in the prefix never change.** After a cancelled or failed sweep, the counter stays the same, so you can try again with the same label. Once the last value is used (99 with 2 digits), the window shows an error, and Run won't start until you change "Digits" or "Starting from".

- The label is shown in the graph window's right panel, where you can change it. "Save Raw Data" and "Save Peak Info" use the changed label. **If you change only the counter within the range, the counter here continues from it.** For example, change SN05 to SN04, and the next label is SN05. Any other change is for that sweep only: Auto-run then stops in the config window, so you can check the label.

- To measure a sweep again, check "Retake" under Label/SN in the graph window. The counter then doesn't increase, so the next sweep gets the same label. If you also changed the label there, it gets the changed one.

- You can also change the label in "Save Peak Info". But the change only lives in the dialog.


**Sublabel**

- Check "Add Sublabel" to give each sweep a second label, such as a tube number. It is enabled only while "Add Label/SN" is checked.

- "Column Name" is the name of the Save Peak Info column the sublabel goes in, like Tube (default). It can't be the name of one of existing columns, like Temp. (°C).

- The prefix and the counter work the same way as the label's.

- **Like the label, the sublabel's counter increases by 1 after each sweep.** If you change the label's counter in the graph window, the sublabel's counter also changes by the same amount. With "Retake" checked, neither counter increases.

- In Save Peak Info, the sublabel is in the box next to Label/SN, titled with its column name. For a new file, add its column from the "Add Column…" list, where it's listed by its column name too. In an existing file, it goes in the column with that name. In the table, "Sublabel" is shown above its column. 

- Changes to the sublabel in Save Peak Info lives only in it, like the label.

**Autosave Raw Data**

- If "Autosave Raw Data" is checked, the raw data is saved to the Raw Data folder after each sweep.

- With a label, the file name is "<label>_<time>.csv". Without one, it's "<time>.csv". The time is when you click Run, in the form YYYY-MM-DD_hh-mm-ss. The name is previewed below the checkbox, where ".../" stands for the data folder. The graph window shows a status message with the file name, or an error if the save failed.


**Remind Me to Save Peak Info**

- If "Remind Me to Save Peak Info" is checked, the graph window shows a warning when you click "Close Window" or "Close & Repeat" if you haven't saved any peak info yet. The window's X button closes the window without a warning. If "Retake" is checked under Label/SN, there's no warning either.
"""