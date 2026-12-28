/* What the two preloaded files share. */
#define PLUGIN ".vst3/"            /* in the path of the plug-in */
#define HOST "pedalboard_native"   /* in the path of what loads it */

/* Whether the code at this address belongs to a library with this in its path. */
int called_from(void *address, const char *part_of_path);
