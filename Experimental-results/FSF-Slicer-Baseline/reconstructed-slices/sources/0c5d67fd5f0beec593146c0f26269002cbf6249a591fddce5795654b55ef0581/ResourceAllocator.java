public class ResourceAllocator {

    public static int allocateResources(int request) {
        int MAX_REQUEST = 35;
        if (request > MAX_REQUEST) {
            request = MAX_REQUEST;
        }
        int allocated = request * 2 - 10;
        return allocated;
    }
}
