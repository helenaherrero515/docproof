**Example 1: To create a widget from a settings file**

The following ``create-widget`` example reads its settings from a JSON file. ::

    aws widgets create-widget \
        --cli-input-json file://widget.json

Contents of widget.json::

    {
        "Name": "first",
        "Size": 2
    }

Output::

    {
        "WidgetId": "widget-1234EXAMPLE"
    }

**Example 2: The same example with its line break lost**

Here the source lost the line break after the command, so the ``Contents of`` line sits
inside the literal block and everything down to ``Output::`` is one block. ::

    aws widgets create-widget \
        --cli-input-json file://widget.jsonContents of widget.json::

    {
        "Name": "second",
        "Size": 2
    }

Output::

    {
        "WidgetId": "widget-5678EXAMPLE"
    }

**Example 3: To list widgets as text**

The following ``list-widgets`` example prints one widget per line. ::

    aws widgets list-widgets --output text

Output::

    WIDGETS    first    2
    WIDGETS    second   2
