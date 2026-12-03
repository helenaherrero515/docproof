**To create a widget**

The following ``create-widget`` example creates a widget named bolt. ::

    aws widgets create-widget \
        --name bolt \
        --colour red

Output::

    {
        "widgetId": "w-0123456789",
        "name": "bolt"
    }

**To create a widget from a file**

The following ``create-widget`` example reads the widget from a file. ::

    aws widgets create-widget \
        --cli-input-json file://widget.json

This command produces no output.

**To create a widget in another shop**

The following ``create-widget`` example names the shop.
The shop must exist before the widget does. ::

    aws widgets create-widget --name nut --shop-id shop-1

Output::

    {
        "widgetId": "w-9876543210",
        "name": "nut"
    }
