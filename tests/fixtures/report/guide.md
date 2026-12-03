# Widget guide

Install the tool, then list what you have:

```bash
aws widgets list-widgets --max-items 5
```

1. Create one:

   ```sh
   aws widgets create-widget \
       --name bolt
   ```

2. Check it from Python:

   ```python
   import widgets

   client = widgets.client()
   print(client.describe(name="bolt"))
   ```

The reply looks like this:

```json
{"name": "bolt"}
```

Delete it when you are done:

~~~bash
aws widgets delete-widget --name bolt
~~~
