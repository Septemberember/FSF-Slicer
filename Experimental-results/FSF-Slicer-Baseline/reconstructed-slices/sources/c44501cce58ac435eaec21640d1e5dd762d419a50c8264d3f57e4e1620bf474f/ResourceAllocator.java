public class ResourceAllocator {

    public static int allocateResources(int request) {
        int MIN_REQUEST = 8;
        if (request < MIN_REQUEST) {
            request = MIN_REQUEST;
        }
        int allocated = request * 2 - 10;
        return allocated;
    }
}
