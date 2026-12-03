# Widget guide

Install the tool:

```sh
pip install widgets
widgets --version
```

It prints the version:

```
widgets 1.2.3
```

Then configure it in `widgets.yaml`:

```yaml
region: north
retries: 3
```

1. Create a widget from Python:

   ```python title="create.py"
   import widgets

   widgets.create(name="first")
   ```

2. The loop it runs is roughly:

   ~~~pseudocode
   for each widget: retry until created
   ~~~
